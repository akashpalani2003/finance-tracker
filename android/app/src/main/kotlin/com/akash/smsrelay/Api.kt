package com.akash.smsrelay

import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

/** A server reply; [status] is null when no connection was made at all. */
data class Reply(val status: Int?, val body: String?) {
    val outcome get() = RelayRules.classify(status, body)
    val description get() = RelayRules.describe(status, body)
}

/**
 * The one route the phone talks to — the tracker's only authenticated one — and
 * it's safe to repeat: the server recognises a message it has already seen.
 */
class Api(private val prefs: Prefs, private val connectTimeoutMs: Int = 8_000, private val readTimeoutMs: Int = 15_000) {

    /**
     * [channel] is "sms" or "rcs" — the server logs which, the row is the same either way.
     * The body is redacted here, the one place every message passes through, so no path
     * can send a balance or an account's digits.
     */
    fun sendSms(sms: Sms, captureOnly: Boolean = false, channel: String = "sms"): Reply =
        post("/api/sms", JSONObject().apply {
            put("body", RelayRules.redact(sms.body))
            put("sender", sms.sender ?: JSONObject.NULL)
            put("received_at", sms.date.toString())
            // The receipt time, not the provider's _id: _id is renumbered when
            // messages are restored from a backup, and a new id would make the server
            // see an old message as a new one.
            put("sms_id", sms.date.toString())
            put("channel", channel)
            if (captureOnly) put("capture_only", true)
        })

    /**
     * Proves the address, the token and the server's SMS setting in one go, and
     * leaves one harmless "ignored" line in the server's capture log saying so.
     */
    fun test(): Reply =
        post("/api/sms", JSONObject().apply {
            put("body", "")
            put("sender", "SMS-RELAY-TEST")
            put("capture_only", true)
        })

    private fun post(path: String, payload: JSONObject): Reply {
        if (!prefs.configured) return Reply(403, "{\"detail\": \"not paired\"}")
        val connection = try {
            URL(prefs.url + path).openConnection() as HttpURLConnection
        } catch (e: IOException) {
            return Reply(null, e.message)
        } catch (e: IllegalArgumentException) {
            return Reply(404, "bad URL: ${prefs.url}")
        }
        return try {
            connection.requestMethod = "POST"
            connection.connectTimeout = connectTimeoutMs
            connection.readTimeout = readTimeoutMs
            connection.doOutput = true
            connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            connection.setRequestProperty("X-Finance-Token", prefs.token)
            connection.outputStream.use { it.write(payload.toString().toByteArray(Charsets.UTF_8)) }
            val status = connection.responseCode
            val stream = if (status >= 400) connection.errorStream else connection.inputStream
            Reply(status, stream?.bufferedReader()?.use { it.readText() })
        } catch (e: IOException) {
            Reply(null, e.message)
        } finally {
            connection.disconnect()
        }
    }
}
