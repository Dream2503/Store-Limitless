package com.storelimitless.mobile

/** Bounded, cancellable health checks after the user starts Colab in a browser. */
internal object ColabStartupWait {
    fun awaitHosted(
        probe: () -> String?,
        cancelled: () -> Boolean,
        skip: () -> Boolean,
        now: () -> Long,
        sleep: (Long) -> Unit,
        onWaiting: (Long) -> Unit,
        timeoutMs: Long = 180_000L,
        intervalMs: Long = 3_000L,
    ): String? {
        require(timeoutMs > 0 && intervalMs > 0)
        val started = now()
        while (!cancelled() && !skip() && now() - started < timeoutMs) {
            onWaiting((now() - started).coerceAtLeast(0L))
            val origin = probe()
            if (cancelled() || skip()) return null
            if (origin != null) return origin
            val remaining = timeoutMs - (now() - started)
            if (remaining > 0) sleep(minOf(intervalMs, remaining))
        }
        return null
    }
}
