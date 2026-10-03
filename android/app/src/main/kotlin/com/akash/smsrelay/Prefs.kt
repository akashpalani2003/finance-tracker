package com.akash.smsrelay

import android.annotation.SuppressLint
import android.content.Context
import android.content.SharedPreferences

/**
 * Everything the relay remembers. Deliberately little: the SMS inbox itself is
 * the queue, so the only delivery state is a cursor — the last message the server
 * accepted — plus a few figures for the status screen.
 */
class Prefs(context: Context) {

    private val sp: SharedPreferences =
        context.applicationContext.getSharedPreferences("relay", Context.MODE_PRIVATE)

    var url: String
        get() = sp.getString("url", "").orEmpty()
        set(value) = sp.edit().putString("url", RelayRules.normalizeUrl(value)).apply()

    var token: String
        get() = sp.getString("token", "").orEmpty()
        set(value) = sp.edit().putString("token", value.trim()).apply()

    var senders: String
        get() = sp.getString("senders", RelayRules.DEFAULT_SENDERS).orEmpty()
        set(value) = sp.edit().putString("senders", value).apply()

    val senderList get() = RelayRules.splitList(senders)
    val configured get() = url.isNotEmpty() && token.isNotEmpty()

    /**
     * (date, _id) of the last inbox message the server accepted or that was skipped
     * on purpose. The first read starts it at "now", so installing the app never
     * imports the inbox's history — that is what the tuning backfill is for, and
     * it never creates rows.
     */
    fun cursor(): Pair<Long, Long> {
        if (!sp.contains("cursor_date")) setCursor(System.currentTimeMillis(), Long.MAX_VALUE)
        return sp.getLong("cursor_date", 0L) to sp.getLong("cursor_id", 0L)
    }

    @SuppressLint("ApplySharedPref")
    fun setCursor(date: Long, id: Long) {
        // commit, not apply: the process can be killed right after a delivery, and
        // a cursor that didn't reach disk only costs a harmless resend — but a
        // cursor written ahead of a delivery would lose a message, so keep it exact.
        sp.edit().putLong("cursor_date", date).putLong("cursor_id", id).commit()
    }

    /**
     * The same, for chat messages in the MMS store, where dates are in seconds.
     * Its own cursor because the two stores number and date their rows
     * separately. It too starts at "now": the update that added chat messages
     * imports none of the past ones.
     */
    fun chatCursor(): Pair<Long, Long> {
        if (!sp.contains("rcs_cursor_date")) setChatCursor(System.currentTimeMillis() / 1000, Long.MAX_VALUE)
        return sp.getLong("rcs_cursor_date", 0L) to sp.getLong("rcs_cursor_id", 0L)
    }

    @SuppressLint("ApplySharedPref")
    fun setChatCursor(dateSec: Long, id: Long) {
        sp.edit().putLong("rcs_cursor_date", dateSec).putLong("rcs_cursor_id", id).commit()
    }

    /** Wind both cursors back so everything since [date] (epoch ms) is sent again. */
    fun rewindTo(date: Long) {
        setCursor(date - 1, Long.MAX_VALUE)
        rewindChatsTo(date)
    }

    /** Wind back chat messages only — SMS already delivered stay delivered. */
    fun rewindChatsTo(date: Long) = setChatCursor(date / 1000 - 1, Long.MAX_VALUE)

    // --- status shown on the screen --------------------------------------------

    var lastCheckAt: Long
        get() = sp.getLong("last_check_at", 0L)
        set(value) = sp.edit().putLong("last_check_at", value).apply()

    var lastDeliveredAt: Long
        get() = sp.getLong("last_delivered_at", 0L)
        set(value) = sp.edit().putLong("last_delivered_at", value).apply()

    var deliveredCount: Long
        get() = sp.getLong("delivered_count", 0L)
        set(value) = sp.edit().putLong("delivered_count", value).apply()

    var lastError: String
        get() = sp.getString("last_error", "").orEmpty()
        set(value) = sp.edit().putString("last_error", value)
            .putLong("last_error_at", if (value.isEmpty()) 0L else System.currentTimeMillis()).apply()

    val lastErrorAt get() = sp.getLong("last_error_at", 0L)

    var backfillStatus: String
        get() = sp.getString("backfill_status", "").orEmpty()
        set(value) = sp.edit().putString("backfill_status", value).apply()

    /**
     * Version 1 also logged Google Pay's notifications. That was switched off —
     * mostly promotions — so its settings go, and anything still queued is
     * dropped rather than sent.
     */
    fun dropNotificationCapture(context: Context) {
        sp.edit().remove("packages").remove("seen_notifications").remove("notifications_delivered").apply()
        java.io.File(context.filesDir, "notifications.jsonl").delete()
    }
}
