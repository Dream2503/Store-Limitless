package com.storelimitless.mobile

/** Standalone JVM test: compile with ColabStartupWait.kt and run the resulting jar. */
fun main() {
    var time = 0L
    var calls = 0
    val elapsed = mutableListOf<Long>()
    fun run(probe: () -> String?, skip: () -> Boolean = { false }, cancel: () -> Boolean = { false }): String? =
        ColabStartupWait.awaitHosted(probe, cancel, skip, { time }, { time += it }, { elapsed.add(it) }, 10L, 3L)

    check(run({ if (++calls == 3) "https://example.trycloudflare.com" else null }) == "https://example.trycloudflare.com")
    check(elapsed == listOf(0L, 3L, 6L))
    time = 0; calls = 0; elapsed.clear()
    check(run({ calls++; null }) == null)
    check(time == 10L && calls == 4 && elapsed == listOf(0L, 3L, 6L, 9L))
    time = 0; calls = 0
    check(run({ calls++; null }, skip = { true }) == null && calls == 0)
    check(run({ calls++; null }, cancel = { true }) == null && calls == 0)
    var skipped = false
    check(run({ skipped = true; "https://example.trycloudflare.com" }, skip = { skipped }) == null)
    println("5 Colab startup checks passed")
}
