import ExpoModulesCore
import AVFoundation
import CryptoKit
import MediaPlayer
import UIKit

#if canImport(ActivityKit)
import ActivityKit
#endif

struct PlayAudioOptions: Record {
  @Field var id: String = ""
  @Field var url: String = ""
  @Field var title: String = ""
  @Field var subtitle: String? = nil
  @Field var volume: Double? = nil
  @Field var isVip: Bool = false
  @Field var previewBudgetMs: Double? = nil
}

struct StartLiveSleepOptions: Record {
  @Field var startEpochMs: Double = 0
  @Field var sleepLabel: String = ""
  @Field var subtitle: String? = nil
  @Field var babyName: String? = nil
  @Field var showBabyNameOnLockScreen: Bool? = nil
  @Field var lang: String? = nil
  @Field var mode: String? = nil
  @Field var isPaused: Bool? = nil
  @Field var pausedElapsedSec: Int? = nil
}

struct UpdateLiveSleepOptions: Record {
  @Field var startEpochMs: Double = 0
  @Field var sleepLabel: String? = nil
  @Field var subtitle: String? = nil
  @Field var babyName: String? = nil
  @Field var showBabyNameOnLockScreen: Bool? = nil
  @Field var mode: String? = nil
  @Field var isPaused: Bool? = nil
  @Field var pausedElapsedSec: Int? = nil
}

public class MishilLockScreenModule: Module {
  private var player: AVQueuePlayer?
  private var playerLooper: AVPlayerLooper?
  private var statusObservation: NSKeyValueObservation?
  private var activeDownloadTask: URLSessionDownloadTask?
  private var playGeneration: Int = 0
  private var currentVolume: Float = 1.0
  private let cacheIOQueue = DispatchQueue(label: "com.mishil.audio.cache.io")

  private static let maxAudioCacheBytes: Int64 = 80 * 1024 * 1024

  private var currentId: String?
  private var currentTitle: String = ""
  private var currentSubtitle: String = "Mışıl Baby"
  private var isVipSession: Bool = true
  private var isPaused: Bool = false

  // Freemium 60sn izleme kotası — ProcessInfo.systemUptime monotonik, duvar saati manipülasyonuna karşı güvenli
  private static let freePreviewCapMs: Double = 60000
  private var cumulativePreviewUsedMs: Double = 0
  private var previewBudgetMs: Double = 0
  private var previewRemainingMs: Double = 0
  private var previewLastResumeUptime: Double = 0
  private var previewTimer: DispatchSourceTimer?

  // Canlı Uyku & Canlı Emzirme (ActivityKit) durumu — iOS 8 saatlik sistem sınırına karşı 7. saatte ön planda tazeleme destekli
  private static let activityStaleAfterSeconds: TimeInterval = 8 * 3600
  private static let activityMaxSleepSeconds: TimeInterval = 16 * 3600
  private static let activityMaxNursingSeconds: TimeInterval = 3 * 3600
  private static let activityRolloverThresholdMs: Double = 7 * 3600 * 1000
  private var sleepStartEpochMs: Double?
  private var activityCreatedAtEpochMs: Double?
  private var sleepLabelStore: String = ""
  private var sleepSubtitleStore: String = ""
  private var sleepBabyName: String?
  private var sleepShowBabyName: Bool = false
  private var sleepModeStore: String = "sleep"
  private var sleepIsPausedStore: Bool = false
  private var sleepPausedElapsedSecStore: Int = 0

  public func definition() -> ModuleDefinition {
    Name("MishilLockScreen")

    Events("onPlaybackStateChanged")

    OnCreate {
      DispatchQueue.main.async {
        self.setupRemoteCommands()
      }
    }

    AsyncFunction("playAudio") { (options: PlayAudioOptions) -> Bool in
      return self.handlePlayAudio(options)
    }.runOnQueue(.main)

    AsyncFunction("pauseAudio") { () -> Void in
      self.pausePlayback(reason: "user")
    }.runOnQueue(.main)

    AsyncFunction("stopAudio") { () -> Void in
      self.stopPlayback(reason: "user")
    }.runOnQueue(.main)

    AsyncFunction("setAudioVolume") { (volume: Double) -> Void in
      let clamped = Float(max(0, min(1, volume)))
      self.currentVolume = clamped
      self.player?.volume = clamped
    }.runOnQueue(.main)

    AsyncFunction("startLiveSleep") { (options: StartLiveSleepOptions) -> Bool in
      return self.handleStartLiveSleep(options)
    }.runOnQueue(.main)

    AsyncFunction("updateLiveSleep") { (options: UpdateLiveSleepOptions) -> Bool in
      return self.handleUpdateLiveSleep(options)
    }.runOnQueue(.main)

    AsyncFunction("stopLiveSleep") { () -> Void in
      self.handleStopLiveSleep()
    }.runOnQueue(.main)

    AsyncFunction("getLockScreenState") { () -> [String: Any?] in
      return self.currentStateDict()
    }.runOnQueue(.main)

    OnDestroy {
      DispatchQueue.main.async {
        self.playGeneration += 1
        self.activeDownloadTask?.cancel()
        self.activeDownloadTask = nil
        self.previewTimer?.cancel()
        self.previewTimer = nil
        self.statusObservation?.invalidate()
        self.statusObservation = nil
        self.player?.pause()
        self.player = nil
        self.playerLooper = nil
      }
    }
  }

  // MARK: - Audio local disk cache (gapless local AVPlayerLooper)

  private func audioCacheDirectory() -> URL? {
    guard let caches = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first else {
      return nil
    }
    let dir = caches.appendingPathComponent("mishil_audio_cache", isDirectory: true)
    if !FileManager.default.fileExists(atPath: dir.path) {
      try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    }
    return dir
  }

  private func cachedAudioURL(for remoteURL: URL) -> URL? {
    guard let dir = audioCacheDirectory() else { return nil }
    let digest = SHA256.hash(data: Data(remoteURL.absoluteString.utf8))
    let hashPrefix = digest.compactMap { String(format: "%02x", $0) }.joined().prefix(32)
    let rawExt = remoteURL.pathExtension.lowercased()
    let ext = (rawExt == "m4a" || rawExt == "mp3" || rawExt == "wav") ? rawExt : "m4a"
    return dir.appendingPathComponent("\(hashPrefix).\(ext)")
  }

  private func isValidCachedAudio(_ fileURL: URL) -> Bool {
    guard FileManager.default.fileExists(atPath: fileURL.path) else { return false }
    if let attrs = try? FileManager.default.attributesOfItem(atPath: fileURL.path),
       let size = attrs[.size] as? NSNumber {
      return size.int64Value > 1024
    }
    return false
  }

  private func pruneAudioCacheIfNeeded(in dir: URL) {
    let keys: [URLResourceKey] = [.contentModificationDateKey, .fileSizeKey]
    guard let files = try? FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: keys, options: .skipsHiddenFiles) else {
      return
    }
    var entries: [(url: URL, size: Int64, mtime: Date)] = []
    var totalSize: Int64 = 0
    for f in files {
      if let vals = try? f.resourceValues(forKeys: Set(keys)) {
        let sz = Int64(vals.fileSize ?? 0)
        let dt = vals.contentModificationDate ?? Date.distantPast
        totalSize += sz
        entries.append((f, sz, dt))
      }
    }
    guard totalSize > Self.maxAudioCacheBytes else { return }
    entries.sort { $0.mtime < $1.mtime }
    for entry in entries {
      if totalSize <= Self.maxAudioCacheBytes { break }
      try? FileManager.default.removeItem(at: entry.url)
      totalSize -= entry.size
    }
  }

  // MARK: - Audio playback

  private func ensureAudioSession() {
    let session = AVAudioSession.sharedInstance()
    try? session.setCategory(.playback, mode: .default, options: [])
    try? session.setActive(true)
  }

  private func attachAndStartPlayer(assetURL: URL, options: PlayAudioOptions, generation: Int) {
    guard self.playGeneration == generation else { return }

    let asset = AVURLAsset(url: assetURL)
    let item = AVPlayerItem(asset: asset)
    let queuePlayer = AVQueuePlayer()
    queuePlayer.volume = self.currentVolume
    let looper = AVPlayerLooper(player: queuePlayer, templateItem: item)

    statusObservation?.invalidate()
    statusObservation = item.observe(\.status, options: [.new]) { [weak self] observedItem, _ in
      guard let self = self else { return }
      if observedItem.status == .failed {
        DispatchQueue.main.async {
          if self.playGeneration == generation {
            self.stopPlayback(reason: "error")
          }
        }
      }
    }

    player?.pause()
    player = queuePlayer
    playerLooper = looper
    isPaused = false
    queuePlayer.play()
    updateNowPlayingInfo()

    if !isVipSession && previewBudgetMs > 0 && previewTimer == nil {
      startPreviewQuota(budgetMs: previewBudgetMs)
    }

    emitState(playing: true, paused: false, id: currentId, reason: "user")
  }

  private func handlePlayAudio(_ options: PlayAudioOptions) -> Bool {
    guard let url = URL(string: options.url) else { return false }
    // Önceki ücretsiz önizleme parçasından harcanan süreyi cumulativePreviewUsedMs içine işle
    if (player != nil || activeDownloadTask != nil) && !isVipSession {
      stopPlayback(reason: "track_switch")
    }
    ensureAudioSession()

    activeDownloadTask?.cancel()
    activeDownloadTask = nil
    previewTimer?.cancel()
    previewTimer = nil
    statusObservation?.invalidate()
    statusObservation = nil
    player?.pause()
    player = nil
    playerLooper = nil

    playGeneration += 1
    let gen = playGeneration

    currentId = options.id
    currentTitle = options.title
    currentSubtitle = options.subtitle ?? "Mışıl Baby"
    currentVolume = Float(max(0, min(1, options.volume ?? Double(currentVolume))))
    isVipSession = options.isVip
    isPaused = false

    if !isVipSession {
      let rawRequested = max(0, options.previewBudgetMs ?? Self.freePreviewCapMs)
      let processRemaining = max(0, Self.freePreviewCapMs - cumulativePreviewUsedMs)
      let budget = min(rawRequested, processRemaining)
      if budget <= 0 {
        cumulativePreviewUsedMs = Self.freePreviewCapMs
        stopPlayback(reason: "preview_quota_exhausted")
        return false
      }
      // JS daha düşük bütçe gönderdiyse önceki oturumlardan kullanılan süreyi yüksek su izine (high-water mark) işle
      cumulativePreviewUsedMs = max(cumulativePreviewUsedMs, Self.freePreviewCapMs - budget)
      previewBudgetMs = budget
      previewRemainingMs = budget
    } else {
      previewBudgetMs = 0
      previewRemainingMs = 0
    }

    // 1) Yerel dosya veya disk önbelleğinde hazır varsa 0 ms ağ gecikmesiyle gapless başlat
    if url.isFileURL {
      attachAndStartPlayer(assetURL: url, options: options, generation: gen)
      return true
    }

    if let cachedURL = cachedAudioURL(for: url), isValidCachedAudio(cachedURL) {
      // LRU erişim tarihini güncelle
      try? FileManager.default.setAttributes([.modificationDate: Date()], ofItemAtPath: cachedURL.path)
      attachAndStartPlayer(assetURL: cachedURL, options: options, generation: gen)
      return true
    }

    // 2) Önbellekte yoksa arka planda yerel diske indirip local AVPlayerLooper başlat (ağ kopmasına %100 dayanıklı)
    guard let targetCacheURL = cachedAudioURL(for: url) else {
      attachAndStartPlayer(assetURL: url, options: options, generation: gen)
      return true
    }

    let task = URLSession.shared.downloadTask(with: url) { [weak self] tempURL, response, error in
      guard let self = self else { return }
      var resolvedURL: URL = url
      let statusOk = (response as? HTTPURLResponse).map { (200...299).contains($0.statusCode) } ?? true
      if error == nil, statusOk, let temp = tempURL {
        resolvedURL = self.cacheIOQueue.sync {
          if self.isValidCachedAudio(targetCacheURL) {
            try? FileManager.default.removeItem(at: temp)
            return targetCacheURL
          }
          do {
            if FileManager.default.fileExists(atPath: targetCacheURL.path) {
              try FileManager.default.removeItem(at: targetCacheURL)
            }
            try FileManager.default.moveItem(at: temp, to: targetCacheURL)
            if let dir = self.audioCacheDirectory() {
              self.pruneAudioCacheIfNeeded(in: dir)
            }
            return self.isValidCachedAudio(targetCacheURL) ? targetCacheURL : url
          } catch {
            try? FileManager.default.removeItem(at: temp)
            return url
          }
        }
      }
      DispatchQueue.main.async {
        guard self.playGeneration == gen else { return }
        self.activeDownloadTask = nil
        self.attachAndStartPlayer(assetURL: resolvedURL, options: options, generation: gen)
      }
    }
    activeDownloadTask = task
    task.resume()
    return true
  }

  private func pausePlayback(reason: String) {
    guard player != nil else { return }
    if !isPaused {
      pausePreviewQuotaAccounting()
    }
    player?.pause()
    isPaused = true
    updateNowPlayingInfo()
    emitState(playing: false, paused: true, id: currentId, reason: reason, previewElapsedMs: currentPreviewElapsedMs())
  }

  private func resumePlaybackFromRemote() {
    guard let p = player else { return }
    if !isVipSession && previewRemainingMs <= 0 {
      return
    }
    p.play()
    isPaused = false
    resumePreviewQuotaAccounting()
    updateNowPlayingInfo()
    emitState(playing: true, paused: false, id: currentId, reason: "remote_play")
  }

  private func stopPlayback(reason: String) {
    playGeneration += 1
    activeDownloadTask?.cancel()
    activeDownloadTask = nil
    if player != nil && !isPaused {
      pausePreviewQuotaAccounting()
    }
    previewTimer?.cancel()
    previewTimer = nil
    statusObservation?.invalidate()
    statusObservation = nil
    player?.pause()
    player = nil
    playerLooper = nil
    let stoppedId = currentId
    currentId = nil
    isPaused = false
    MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
    MPRemoteCommandCenter.shared().playCommand.isEnabled = true
    let elapsed = currentPreviewElapsedMs()
    if !isVipSession && elapsed > 0 {
      cumulativePreviewUsedMs = min(Self.freePreviewCapMs, cumulativePreviewUsedMs + elapsed)
    }
    previewBudgetMs = 0
    previewRemainingMs = 0
    emitState(playing: false, paused: false, id: stoppedId, reason: reason, previewElapsedMs: elapsed)
  }

  // MARK: - Freemium 60sn kota koruması

  private func startPreviewQuota(budgetMs: Double) {
    previewBudgetMs = budgetMs
    previewRemainingMs = budgetMs
    previewLastResumeUptime = ProcessInfo.processInfo.systemUptime
    armPreviewTimer()
  }

  private func armPreviewTimer() {
    previewTimer?.cancel()
    let timer = DispatchSource.makeTimerSource(queue: DispatchQueue.main)
    timer.schedule(deadline: .now() + 0.25, repeating: 0.25)
    timer.setEventHandler { [weak self] in
      self?.tickPreviewQuota()
    }
    previewTimer = timer
    timer.resume()
  }

  private func tickPreviewQuota() {
    guard !isVipSession, player != nil, !isPaused else { return }
    let now = ProcessInfo.processInfo.systemUptime
    let elapsedSinceResume = (now - previewLastResumeUptime) * 1000.0
    let remaining = previewRemainingMs - elapsedSinceResume
    if remaining <= 0 {
      previewRemainingMs = 0
      previewLastResumeUptime = now
      MPRemoteCommandCenter.shared().playCommand.isEnabled = false
      stopPlayback(reason: "preview_quota_exhausted")
    }
  }

  private func pausePreviewQuotaAccounting() {
    guard !isVipSession else { return }
    let now = ProcessInfo.processInfo.systemUptime
    let elapsedSinceResume = (now - previewLastResumeUptime) * 1000.0
    previewRemainingMs = max(0, previewRemainingMs - elapsedSinceResume)
  }

  private func resumePreviewQuotaAccounting() {
    guard !isVipSession else { return }
    previewLastResumeUptime = ProcessInfo.processInfo.systemUptime
  }

  private func currentPreviewElapsedMs() -> Double {
    guard previewBudgetMs > 0 else { return 0 }
    var rem = previewRemainingMs
    if !isVipSession && player != nil && !isPaused {
      let liveDelta = (ProcessInfo.processInfo.systemUptime - previewLastResumeUptime) * 1000.0
      rem = max(0, rem - liveDelta)
    }
    return max(0, min(previewBudgetMs, previewBudgetMs - rem))
  }

  // MARK: - Now Playing / Remote commands

  private func setupRemoteCommands() {
    let center = MPRemoteCommandCenter.shared()

    center.nextTrackCommand.isEnabled = false
    center.previousTrackCommand.isEnabled = false
    center.changePlaybackPositionCommand.isEnabled = false

    center.playCommand.isEnabled = true
    center.playCommand.addTarget { [weak self] _ in
      guard let self = self, self.player != nil else { return .noActionableNowPlayingItem }
      if !self.isVipSession && self.previewRemainingMs <= 0 {
        return .commandFailed
      }
      self.resumePlaybackFromRemote()
      return .success
    }

    center.pauseCommand.isEnabled = true
    center.pauseCommand.addTarget { [weak self] _ in
      guard let self = self, self.player != nil else { return .noActionableNowPlayingItem }
      self.pausePlayback(reason: "remote_pause")
      return .success
    }

    center.togglePlayPauseCommand.isEnabled = true
    center.togglePlayPauseCommand.addTarget { [weak self] _ in
      guard let self = self, self.player != nil else { return .noActionableNowPlayingItem }
      if self.isPaused {
        if !self.isVipSession && self.previewRemainingMs <= 0 { return .commandFailed }
        self.resumePlaybackFromRemote()
      } else {
        self.pausePlayback(reason: "remote_pause")
      }
      return .success
    }

    center.stopCommand.isEnabled = true
    center.stopCommand.addTarget { [weak self] _ in
      guard let self = self, self.player != nil else { return .noActionableNowPlayingItem }
      self.stopPlayback(reason: "remote_stop")
      return .success
    }
  }

  private func updateNowPlayingInfo() {
    var info: [String: Any] = [:]
    info[MPMediaItemPropertyTitle] = currentTitle
    info[MPMediaItemPropertyArtist] = currentSubtitle
    info[MPNowPlayingInfoPropertyIsLiveStream] = true
    info[MPNowPlayingInfoPropertyPlaybackRate] = isPaused ? 0.0 : 1.0

    if let iconImage = UIImage(named: "AppIcon") ?? UIApplication.shared.icon {
      let artwork = MPMediaItemArtwork(boundsSize: iconImage.size) { _ in iconImage }
      info[MPMediaItemPropertyArtwork] = artwork
    }

    MPNowPlayingInfoCenter.default().nowPlayingInfo = info
  }

  private func emitState(playing: Bool, paused: Bool, id: String?, reason: String, previewElapsedMs: Double? = nil) {
    var payload: [String: Any] = [
      "playing": playing,
      "paused": paused,
      "id": id as Any,
      "reason": reason,
    ]
    if let elapsed = previewElapsedMs {
      payload["previewElapsedMs"] = elapsed
    }
    sendEvent("onPlaybackStateChanged", payload)
  }

  // MARK: - Live Sleep & Nursing (ActivityKit)

  private func stripLeadingActivityEmoji(_ raw: String) -> String {
    if raw.hasPrefix("🤱 ") { return String(raw.dropFirst(2)) }
    if raw.hasPrefix("🌙 ") { return String(raw.dropFirst(2)) }
    return raw
  }

  private func resolveDisplayTitle(sleepLabel: String, babyName: String?, showBabyName: Bool, mode: String) -> String {
    let icon = (mode == "nursing") ? "🤱" : "🌙"
    let cleanLabel = stripLeadingActivityEmoji(sleepLabel)
    if showBabyName, let name = babyName, !name.isEmpty, mode != "nursing" {
      return "\(icon) \(name)"
    }
    return "\(icon) \(cleanLabel)"
  }

  private func computeActivityStaleDate(startEpochMs: Double, mode: String) -> Date {
    let now = Date()
    let maxWindow = (mode == "nursing") ? Self.activityMaxNursingSeconds : Self.activityMaxSleepSeconds
    let maxEnd = Date(timeIntervalSince1970: startEpochMs / 1000.0).addingTimeInterval(maxWindow)
    let eightHoursFromNow = now.addingTimeInterval(Self.activityStaleAfterSeconds)
    return min(eightHoursFromNow, max(now.addingTimeInterval(60), maxEnd))
  }

  private func hasHealthySystemLiveActivity() -> Bool {
    #if canImport(ActivityKit)
    if #available(iOS 16.2, *) {
      guard let active = Activity<MishilSleepAttributes>.activities.first(where: { $0.activityState == .active }) else {
        return false
      }
      _ = active
      if let createdMs = activityCreatedAtEpochMs {
        let ageMs = Date().timeIntervalSince1970 * 1000.0 - createdMs
        if ageMs >= Self.activityRolloverThresholdMs {
          return false
        }
      }
      return true
    }
    #endif
    return false
  }

  private func handleStartLiveSleep(_ options: StartLiveSleepOptions) -> Bool {
    sleepStartEpochMs = options.startEpochMs
    sleepLabelStore = options.sleepLabel
    sleepSubtitleStore = options.subtitle ?? ""
    sleepBabyName = options.babyName
    sleepShowBabyName = options.showBabyNameOnLockScreen ?? false
    sleepModeStore = (options.mode == "nursing") ? "nursing" : "sleep"
    sleepIsPausedStore = options.isPaused ?? false
    sleepPausedElapsedSecStore = max(0, options.pausedElapsedSec ?? 0)

    #if canImport(ActivityKit)
    if #available(iOS 16.2, *) {
      let displayTitle = resolveDisplayTitle(
        sleepLabel: sleepLabelStore,
        babyName: sleepBabyName,
        showBabyName: sleepShowBabyName,
        mode: sleepModeStore
      )
      let state = MishilSleepAttributes.ContentState(
        startEpochMs: options.startEpochMs,
        sleepLabel: sleepLabelStore,
        subtitle: sleepSubtitleStore,
        displayTitle: displayTitle,
        mode: sleepModeStore,
        isPaused: sleepIsPausedStore,
        pausedElapsedSec: sleepPausedElapsedSecStore
      )
      let staleDate = computeActivityStaleDate(startEpochMs: options.startEpochMs, mode: sleepModeStore)
      let nowMs = Date().timeIntervalSince1970 * 1000.0
      let existing = Activity<MishilSleepAttributes>.activities
      let activeCandidates = existing.filter { $0.activityState == .active }
      let needsRollover: Bool = {
        guard let createdMs = activityCreatedAtEpochMs else { return false }
        return (nowMs - createdMs) >= Self.activityRolloverThresholdMs
      }()

      if let reusable = activeCandidates.first, !needsRollover {
        Task {
          await reusable.update(ActivityContent(state: state, staleDate: staleDate))
        }
        for extra in existing where extra.id != reusable.id {
          Task { await extra.end(nil, dismissalPolicy: .immediate) }
        }
        if activityCreatedAtEpochMs == nil {
          activityCreatedAtEpochMs = nowMs
        }
        return true
      }

      // Yenileme (7+ saat) veya sistem tarafından sonlandırılmış eski aktivite varsa temizle ve taze 8 saatlik pencere aç
      for old in existing {
        Task { await old.end(nil, dismissalPolicy: .immediate) }
      }

      let attributes = MishilSleepAttributes(sessionId: UUID().uuidString)
      do {
        _ = try Activity.request(
          attributes: attributes,
          content: ActivityContent(state: state, staleDate: staleDate),
          pushType: nil
        )
        activityCreatedAtEpochMs = nowMs
        return true
      } catch {
        return false
      }
    }
    #endif
    return false
  }

  private func handleUpdateLiveSleep(_ options: UpdateLiveSleepOptions) -> Bool {
    sleepStartEpochMs = options.startEpochMs
    if let label = options.sleepLabel { sleepLabelStore = label }
    if let subtitle = options.subtitle { sleepSubtitleStore = subtitle }
    if let name = options.babyName { sleepBabyName = name }
    if let show = options.showBabyNameOnLockScreen { sleepShowBabyName = show }
    if let m = options.mode { sleepModeStore = (m == "nursing") ? "nursing" : "sleep" }
    if let p = options.isPaused { sleepIsPausedStore = p }
    if let sec = options.pausedElapsedSec { sleepPausedElapsedSecStore = max(0, sec) }

    #if canImport(ActivityKit)
    if #available(iOS 16.2, *) {
      let displayTitle = resolveDisplayTitle(
        sleepLabel: sleepLabelStore,
        babyName: sleepBabyName,
        showBabyName: sleepShowBabyName,
        mode: sleepModeStore
      )
      let state = MishilSleepAttributes.ContentState(
        startEpochMs: options.startEpochMs,
        sleepLabel: sleepLabelStore,
        subtitle: sleepSubtitleStore,
        displayTitle: displayTitle,
        mode: sleepModeStore,
        isPaused: sleepIsPausedStore,
        pausedElapsedSec: sleepPausedElapsedSecStore
      )
      let staleDate = computeActivityStaleDate(startEpochMs: options.startEpochMs, mode: sleepModeStore)
      let nowMs = Date().timeIntervalSince1970 * 1000.0
      let needsRollover = activityCreatedAtEpochMs != nil && (nowMs - activityCreatedAtEpochMs!) >= Self.activityRolloverThresholdMs
      let activeActivity = Activity<MishilSleepAttributes>.activities.first(where: { $0.activityState == .active })

      if let activity = activeActivity, !needsRollover {
        Task {
          await activity.update(ActivityContent(state: state, staleDate: staleDate))
        }
        return true
      }

      // iOS 8 saat sınırıyla aktiviteyi düşürdüyse ve uygulama ön plandaysa aynı başlangıç saatiyle otomatik yeniden kur
      if UIApplication.shared.applicationState == .active {
        var recreateOptions = StartLiveSleepOptions()
        recreateOptions.startEpochMs = options.startEpochMs
        recreateOptions.sleepLabel = sleepLabelStore
        recreateOptions.subtitle = sleepSubtitleStore
        recreateOptions.babyName = sleepBabyName
        recreateOptions.showBabyNameOnLockScreen = sleepShowBabyName
        recreateOptions.mode = sleepModeStore
        recreateOptions.isPaused = sleepIsPausedStore
        recreateOptions.pausedElapsedSec = sleepPausedElapsedSecStore
        return handleStartLiveSleep(recreateOptions)
      }
      return false
    }
    #endif
    return false
  }

  private func handleStopLiveSleep() {
    sleepStartEpochMs = nil
    activityCreatedAtEpochMs = nil
    sleepModeStore = "sleep"
    sleepIsPausedStore = false
    sleepPausedElapsedSecStore = 0
    #if canImport(ActivityKit)
    if #available(iOS 16.2, *) {
      let existing = Activity<MishilSleepAttributes>.activities
      for activity in existing {
        Task { await activity.end(nil, dismissalPolicy: .immediate) }
      }
    }
    #endif
  }

  // MARK: - State snapshot

  private func currentStateDict() -> [String: Any?] {
    let systemSleepHealthy = sleepStartEpochMs != nil && hasHealthySystemLiveActivity()
    return [
      "audioPlaying": player != nil && !isPaused,
      "audioPaused": isPaused,
      "audioId": currentId,
      "previewElapsedMs": currentPreviewElapsedMs(),
      "previewExhausted": !isVipSession && previewBudgetMs > 0 && previewRemainingMs <= 0,
      "sleepActive": systemSleepHealthy,
      "sleepStartEpochMs": systemSleepHealthy ? sleepStartEpochMs : nil,
      "activityMode": systemSleepHealthy ? sleepModeStore : nil,
      "activityPaused": systemSleepHealthy ? sleepIsPausedStore : false,
    ]
  }
}

private extension UIApplication {
  var icon: UIImage? {
    guard
      let iconsDictionary = Bundle.main.infoDictionary?["CFBundleIcons"] as? [String: Any],
      let primaryIconsDictionary = iconsDictionary["CFBundlePrimaryIcon"] as? [String: Any],
      let iconFiles = primaryIconsDictionary["CFBundleIconFiles"] as? [String],
      let lastIcon = iconFiles.last
    else { return nil }
    return UIImage(named: lastIcon)
  }
}
