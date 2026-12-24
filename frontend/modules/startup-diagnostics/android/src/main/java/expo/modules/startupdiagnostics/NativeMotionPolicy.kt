package expo.modules.startupdiagnostics

/** Pure, fail-closed admission policy shared by boot and real motion broadcasts. */
object NativeMotionPolicy {
  fun allowed(owner: String, generation: Long, revoked: Boolean, shutdown: Boolean,
    mutations: Boolean, boundOwner: String, boundGeneration: Long, permissions: Boolean): Boolean =
    permissions && owner.split(":").size == 2 && owner.split(":").all { it.isNotBlank() } &&
      generation >= 0 && !revoked && !shutdown && !mutations &&
      owner == boundOwner && generation == boundGeneration

  /**
   * "enabled" survives a reboot or a refused service start without anything
   * running, and start() is then a no-op. Restart after boot, or when no
   * accepted fix has arrived for 45 minutes (at most once per 15 minutes).
   */
  fun needsRestart(boot: Boolean, capturedAt: Long, lastRestartAt: Long, now: Long): Boolean =
    boot || (capturedAt > 0 && now - capturedAt >= 45 * 60_000L &&
      (lastRestartAt > now || now - lastRestartAt >= 15 * 60_000L))

  fun freshTransition(eventNanos: Long, lastNanos: Long, nowNanos: Long): Boolean =
    eventNanos > 0 && eventNanos <= nowNanos && nowNanos - eventNanos <= 120_000_000_000L &&
      (lastNanos > nowNanos || eventNanos > lastNanos)
}
