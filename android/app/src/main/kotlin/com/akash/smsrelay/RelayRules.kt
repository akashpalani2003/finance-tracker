package com.akash.smsrelay

/**
 * Every decision the relay makes that doesn't need a phone to test: which
 * messages are the bank's, which must never leave the phone, and what a server
 * reply means for the cursor.
 *
 * Kept free of Android and org.json on purpose, so it runs as a plain JVM test.
 */
object RelayRules {

    /**
     * "CANBNK" finds the SMS headers (AD-CANBNK-S, JD-CANBNK-S, …) and "Canara
     * Bank" the bank's chat (RCS) agent, canara_bank_rl0i4xa6_agent@rbm.goog.
     */
    const val DEFAULT_SENDERS = "CANBNK, Canara Bank"

    /** Used when Android won't say which app is the default for SMS. */
    const val GOOGLE_MESSAGES = "com.google.android.apps.messaging"

    /**
     * How long a chat message may sit in the MMS store with its sender or text
     * not yet written before it's treated as having none. Google Messages writes
     * the parts a moment after the row; skipping too early would lose it.
     */
    const val CHAT_SETTLE_MS = 120_000L

    /** How far back "Send history for tuning" reaches. */
    const val BACKFILL_DAYS = 90

    /** What the drain does after one POST. */
    enum class Outcome {
        /** The Mac has it (created, captured, ignored or already seen) — move on. */
        ADVANCE,

        /** The message itself was refused. Skip it so it can't block the queue forever. */
        SKIP,

        /** Mac asleep, Tailscale off, a timeout, a 5xx — try again on the next trigger. */
        RETRY,

        /** Token, URL or server setup is wrong. Retrying changes nothing until it's fixed. */
        STOP,
    }

    // Only what is a live credential. Everything else from the bank is the Mac's
    // to judge — parser.should_skip already ignores promos and AutoPay notices.
    private val CREDENTIAL = listOf(
        Regex("""\bOTP\b""", RegexOption.IGNORE_CASE),
        Regex("""one\s*time\s*password""", RegexOption.IGNORE_CASE),
        Regex("""verification\s+code""", RegexOption.IGNORE_CASE),
    )

    fun carriesCredential(vararg texts: String?): Boolean =
        texts.any { text -> text != null && CREDENTIAL.any { it.containsMatchIn(text) } }

    /** "CANBNK, canara ,," -> ["CANBNK", "canara"] */
    fun splitList(raw: String?): List<String> =
        raw.orEmpty().split(',', '\n').map { it.trim() }.filter { it.isNotEmpty() }

    /** Letters and digits only, lower-cased: "Canara Bank" -> "canarabank". */
    fun squash(text: String): String =
        text.lowercase().filter { it in 'a'..'z' || it in '0'..'9' }

    /**
     * Whether a sender is the bank's, however it's written. Canara's SMS headers
     * rotate their prefix and suffix (AD-CANBNK-S, JD-CANBNK-S) and its chat
     * messages come from canara_bank_rl0i4xa6_agent@rbm.goog, so both sides are
     * reduced to letters and digits first — exactly as sms_ingest.sender_allowed
     * does on the Mac. A blank entry matches nothing, not everything.
     */
    fun isBankSender(sender: String?, senders: List<String>): Boolean {
        if (sender.isNullOrBlank()) return false
        val squashed = squash(sender)
        return senders.map(::squash).any { it.isNotEmpty() && it in squashed }
    }

    /**
     * A bank chat message whose sender or text isn't in the store yet: wait for
     * it (don't move the cursor) while it's young, give up once it has had time.
     */
    fun chatNotReadyYet(missingParts: Boolean, ageMs: Long): Boolean =
        missingParts && ageMs < CHAT_SETTLE_MS

    fun classify(httpStatus: Int?, responseBody: String?): Outcome {
        if (httpStatus == null) return Outcome.RETRY          // no connection at all
        return when {
            httpStatus in 200..299 ->
                // A 200 that isn't this server's JSON means the URL points somewhere
                // else — a captive portal, the wrong host. Advancing on that would
                // silently throw messages away.
                if (looksLikeServerReply(responseBody)) Outcome.ADVANCE else Outcome.STOP
            // The message itself: malformed, too large, failed validation.
            httpStatus == 400 || httpStatus == 413 || httpStatus == 422 -> Outcome.SKIP
            httpStatus == 408 || httpStatus == 429 -> Outcome.RETRY
            // 403 bad token, 404/405 wrong URL or an old server, 503 ingest off or
            // unconfigured. Skipping here would advance past every message.
            httpStatus in 400..499 || httpStatus == 503 -> Outcome.STOP
            else -> Outcome.RETRY                              // 5xx: Tailscale serve up, uvicorn down
        }
    }

    fun looksLikeServerReply(body: String?): Boolean {
        val text = body?.trim() ?: return false
        return text.startsWith("{") && text.contains("\"status\"")
    }

    /** What to tell him when a drain stops, in words rather than a status code. */
    fun describe(httpStatus: Int?, responseBody: String?): String = when {
        httpStatus == null -> "Can't reach the Mac — is it awake, and is Tailscale on?"
        httpStatus == 403 -> "The Mac rejected the token. Pair again or check sms_ingest_token."
        httpStatus == 503 -> "SMS import is off or has no token on the Mac (${snippet(responseBody)})."
        httpStatus == 404 || httpStatus == 405 ->
            "That URL has no /api/sms — check the address, or restart ./run.sh on the Mac."
        httpStatus in 200..299 -> "The URL answered, but not like the tracker. Check the address."
        else -> "HTTP $httpStatus: ${snippet(responseBody)}"
    }

    private fun snippet(body: String?): String = body.orEmpty().trim().take(120)

    /** "https://mac.tail1234.ts.net/" -> "https://mac.tail1234.ts.net"; bare hosts get https. */
    fun normalizeUrl(raw: String?): String {
        var url = raw.orEmpty().trim().trimEnd('/')
        if (url.isEmpty()) return url
        if (!url.startsWith("http://") && !url.startsWith("https://")) url = "https://$url"
        return url
    }
}
