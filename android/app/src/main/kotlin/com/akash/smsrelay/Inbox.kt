package com.akash.smsrelay

import android.content.Context
import android.net.Uri

/** One message as the phone's SMS store holds it. */
data class Sms(val id: Long, val date: Long, val sender: String?, val body: String)

/** A chat message's place in the MMS store; `dateSec` is in seconds, as MMS keeps it. */
data class Chat(val id: Long, val dateSec: Long)

/**
 * Reads the system SMS inbox — the relay's queue. Whatever the default SMS app
 * has written here is what gets delivered, so a missed broadcast, a killed
 * process or a reboot only delays a message; none of them can lose it.
 *
 * The sender filter is part of the query, so personal messages are never even
 * read into this process. Canara's chat messages live in the MMS store instead —
 * see the second half of this file.
 */
object Inbox {

    private val INBOX: Uri = Uri.parse("content://sms/inbox")
    private val COLUMNS = arrayOf("_id", "date", "address", "body")

    /** Bank messages after the cursor, oldest first. */
    fun after(context: Context, cursorDate: Long, cursorId: Long, senders: List<String>, limit: Int): List<Sms> {
        if (senders.isEmpty()) return emptyList()
        val (senderWhere, senderArgs) = senderClause(senders)
        return query(
            context,
            "(date > ? OR (date = ? AND _id > ?)) AND ($senderWhere)",
            arrayOf(cursorDate.toString(), cursorDate.toString(), cursorId.toString()) + senderArgs,
            limit,
        )
    }

    /** How many bank messages are waiting, for the status line. Reads ids only, never bodies. */
    fun countAfter(context: Context, cursorDate: Long, cursorId: Long, senders: List<String>): Int {
        if (senders.isEmpty()) return 0
        val (senderWhere, senderArgs) = senderClause(senders)
        return context.contentResolver.query(
            INBOX, arrayOf("_id"),
            "(date > ? OR (date = ? AND _id > ?)) AND ($senderWhere)",
            arrayOf(cursorDate.toString(), cursorDate.toString(), cursorId.toString()) + senderArgs,
            null,
        )?.use { it.count } ?: 0
    }

    /**
     * The bank's messages since [date] — the tuning backfill. Bank senders only,
     * like the live path: it once also took any SMS that mentioned Canara, to find
     * sender ids nobody had listed, but that net caught friends' and other apps'
     * texts too, and on a public server only the bank's own messages may arrive.
     */
    fun backfill(context: Context, date: Long, senders: List<String>, limit: Int): List<Sms> {
        if (senders.isEmpty()) return emptyList()
        val (senderWhere, senderArgs) = senderClause(senders)
        return query(context, "date >= ? AND ($senderWhere)", arrayOf(date.toString()) + senderArgs, limit)
    }

    /** address LIKE %CANBNK% for each sender; SQLite's LIKE is case-insensitive for ASCII. */
    private fun senderClause(senders: List<String>): Pair<String, Array<String>> {
        val where = senders.joinToString(" OR ") { "address LIKE ? ESCAPE '\\'" }
        val args = senders.map { "%" + it.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" }
        return where to args.toTypedArray()
    }

    // --- chat (RCS) messages --------------------------------------------------
    //
    // Canara's verified "Canara Bank" messages aren't SMS: they're Google RCS
    // business messages, which Google Messages files in the telephony MMS store —
    // a row in content://mms (dates in seconds), the sender in
    // content://mms/<id>/addr (type 137 is "from"), the text in content://mms/part.
    // Rows are read without their text; only a bank sender's text is ever read,
    // so a friend's chat never enters this process.

    private val MMS: Uri = Uri.parse("content://mms")
    private val MMS_PARTS: Uri = Uri.parse("content://mms/part")
    private const val FROM = 137

    /** Received chat messages after the cursor, oldest first — any sender. */
    fun chatsAfter(context: Context, cursorDateSec: Long, cursorId: Long, limit: Int): List<Chat> =
        chats(context, "msg_box = 1 AND (date > ? OR (date = ? AND _id > ?))",
            arrayOf(cursorDateSec.toString(), cursorDateSec.toString(), cursorId.toString()), limit)

    /** Received chat messages since [dateSec] — the tuning backfill. */
    fun chatsSince(context: Context, dateSec: Long, limit: Int): List<Chat> =
        chats(context, "msg_box = 1 AND date >= ?", arrayOf(dateSec.toString()), limit)

    private fun chats(context: Context, where: String, args: Array<String>, limit: Int): List<Chat> {
        val out = ArrayList<Chat>()
        context.contentResolver.query(MMS, arrayOf("_id", "date"), where, args, "date ASC, _id ASC")?.use { c ->
            while (c.moveToNext() && out.size < limit) out += Chat(c.getLong(0), c.getLong(1))
        }
        return out
    }

    fun chatSender(context: Context, id: Long): String? =
        context.contentResolver.query(
            Uri.parse("content://mms/$id/addr"), arrayOf("address"), "type = $FROM", null, null,
        )?.use { c -> if (c.moveToFirst()) c.getString(0) else null }

    fun chatText(context: Context, id: Long): String {
        val parts = ArrayList<String>()
        context.contentResolver.query(
            MMS_PARTS, arrayOf("text"), "mid = ? AND ct = 'text/plain'", arrayOf(id.toString()), "_id ASC",
        )?.use { c -> while (c.moveToNext()) c.getString(0)?.let { parts += it } }
        return parts.joinToString("\n").trim()
    }

    /**
     * How many of the chat messages after the cursor are the bank's, looking at
     * no more than [limit] of them — one sender lookup each, so this stays cheap
     * however far behind the cursor is. The flag says the limit was reached.
     * Reads senders only.
     */
    fun bankChatCountAfter(context: Context, cursorDateSec: Long, cursorId: Long, senders: List<String>,
                           limit: Int = 100): Pair<Int, Boolean> {
        val chats = chatsAfter(context, cursorDateSec, cursorId, limit)
        return chats.count { RelayRules.isBankSender(chatSender(context, it.id), senders) } to (chats.size >= limit)
    }

    private fun query(context: Context, where: String, args: Array<String>, limit: Int): List<Sms> {
        val out = ArrayList<Sms>()
        context.contentResolver.query(INBOX, COLUMNS, where, args, "date ASC, _id ASC")?.use { c ->
            val id = c.getColumnIndexOrThrow("_id")
            val date = c.getColumnIndexOrThrow("date")
            val address = c.getColumnIndexOrThrow("address")
            val body = c.getColumnIndexOrThrow("body")
            while (c.moveToNext() && out.size < limit) {
                out += Sms(c.getLong(id), c.getLong(date), c.getString(address), c.getString(body).orEmpty())
            }
        }
        return out
    }
}
