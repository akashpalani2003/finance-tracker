package com.akash.smsrelay

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import java.text.DateFormat
import java.util.Date
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.thread

/**
 * Delivers what's waiting: bank SMS after the SMS cursor, then the bank's chat
 * (RCS) messages after the chat cursor.
 *
 * Everything that can trigger this — a new SMS, a Messages notification, a job,
 * a button — just calls [drain]. Only one runs at a time; a trigger that arrives
 * mid-run asks the running one to go round again rather than being dropped, since
 * whatever woke it may have arrived after that run looked.
 */
object Relay {

    private val lock = ReentrantLock()
    @Volatile private var again = false
    private val waking = AtomicBoolean(false)

    fun hasSmsPermission(context: Context) =
        context.checkSelfPermission(Manifest.permission.READ_SMS) == PackageManager.PERMISSION_GRANTED

    fun drain(context: Context, deadline: Long = System.currentTimeMillis() + TimeUnit.MINUTES.toMillis(9),
              api: Api = Api(Prefs(context))) {
        if (!lock.tryLock()) {
            again = true
            return
        }
        try {
            do {
                again = false
                drainOnce(context, deadline, api)
            } while (again && System.currentTimeMillis() < deadline)
        } finally {
            lock.unlock()
        }
    }

    private fun drainOnce(context: Context, deadline: Long, api: Api) {
        val prefs = Prefs(context)
        prefs.lastCheckAt = System.currentTimeMillis()
        if (!prefs.configured) {
            prefs.lastError = "Not paired yet — run scripts/pair_phone.sh on the Mac."
            return
        }
        if (!hasSmsPermission(context)) {
            prefs.lastError = "SMS permission isn't granted, so bank messages can't be read."
            return
        }
        val sms = drainSms(context, prefs, api, deadline)
        // No point queueing up a second timeout against a Mac that just didn't answer.
        val chats = if (sms.reachedMac) drainChats(context, prefs, api, deadline) else Stop(null)
        prefs.lastError = sms.problem ?: chats.problem ?: ""
    }

    /** Why a drain stopped; [reachedMac] is false when the Mac didn't answer or refused the setup. */
    private class Stop(val problem: String?, val reachedMac: Boolean = true)

    private fun drainSms(context: Context, prefs: Prefs, api: Api, deadline: Long): Stop {
        var (cursorDate, cursorId) = prefs.cursor()
        var skipped: String? = null
        while (System.currentTimeMillis() < deadline) {
            val batch = try {
                Inbox.after(context, cursorDate, cursorId, prefs.senderList, limit = 100)
            } catch (e: SecurityException) {
                return Stop("SMS permission was withdrawn.")
            }
            if (batch.isEmpty()) return Stop(skipped)
            for (sms in batch) {
                if (System.currentTimeMillis() >= deadline) return Stop(skipped)
                // An OTP is a live credential: it never leaves the phone, and the
                // cursor moves past it exactly as if it had been delivered.
                if (!RelayRules.carriesCredential(sms.body)) {
                    val reply = api.sendSms(sms)
                    when (reply.outcome) {
                        RelayRules.Outcome.ADVANCE -> {
                            prefs.deliveredCount = prefs.deliveredCount + 1
                            prefs.lastDeliveredAt = System.currentTimeMillis()
                        }
                        RelayRules.Outcome.SKIP ->
                            skipped = "Skipped a message from ${sms.sender} the Mac refused: ${reply.description}"
                        RelayRules.Outcome.RETRY, RelayRules.Outcome.STOP ->
                            return Stop(reply.description, reachedMac = false)
                    }
                }
                cursorDate = sms.date
                cursorId = sms.id
                prefs.setCursor(cursorDate, cursorId)
            }
        }
        return Stop(skipped)
    }

    /**
     * Canara's chat messages, from the MMS store. Same loop as [drainSms] with
     * two differences: the sender filter can't be part of the query (senders sit
     * in a separate table), so each row's sender is read first and only a bank
     * sender's text is read at all; and a bank row whose sender or text Google
     * Messages hasn't finished writing is waited for rather than skipped.
     */
    private fun drainChats(context: Context, prefs: Prefs, api: Api, deadline: Long): Stop {
        var (cursorDate, cursorId) = prefs.chatCursor()
        var skipped: String? = null
        while (System.currentTimeMillis() < deadline) {
            val batch = try {
                Inbox.chatsAfter(context, cursorDate, cursorId, limit = 100)
            } catch (e: SecurityException) {
                return Stop("SMS permission was withdrawn.")
            }
            if (batch.isEmpty()) return Stop(skipped)
            for (chat in batch) {
                if (System.currentTimeMillis() >= deadline) return Stop(skipped)
                val sender = Inbox.chatSender(context, chat.id)
                val bank = RelayRules.isBankSender(sender, prefs.senderList)
                val ageMs = System.currentTimeMillis() - chat.dateSec * 1000
                if (RelayRules.chatNotReadyYet(sender == null, ageMs)) return Stop(skipped)
                if (bank) {
                    val body = Inbox.chatText(context, chat.id)
                    if (RelayRules.chatNotReadyYet(body.isEmpty(), ageMs)) return Stop(skipped)
                    if (body.isNotEmpty() && !RelayRules.carriesCredential(body)) {
                        val reply = api.sendSms(Sms(chat.id, chat.dateSec * 1000, sender, body), channel = "rcs")
                        when (reply.outcome) {
                            RelayRules.Outcome.ADVANCE -> {
                                prefs.deliveredCount = prefs.deliveredCount + 1
                                prefs.lastDeliveredAt = System.currentTimeMillis()
                            }
                            RelayRules.Outcome.SKIP ->
                                skipped = "Skipped a chat message the Mac refused: ${reply.description}"
                            RelayRules.Outcome.RETRY, RelayRules.Outcome.STOP ->
                                return Stop(reply.description, reachedMac = false)
                        }
                    }
                }
                cursorDate = chat.dateSec
                cursorId = chat.id
                prefs.setChatCursor(cursorDate, cursorId)
            }
        }
        return Stop(skipped)
    }

    /**
     * Google Messages posted a notification — possibly a chat message from the
     * bank, which sends no SMS broadcast to wake the relay the way an SMS does.
     * Give the MMS store a few seconds to receive it, then deliver. Several
     * notifications in a burst share one wake-up.
     */
    fun wakeForChat(context: Context) {
        Jobs.sendSoon(context, delayMs = 15_000)        // in case this process is stopped mid-wait
        if (!waking.compareAndSet(false, true)) return
        val app = context.applicationContext
        thread(name = "relay-chat") {
            try {
                val prefs = Prefs(app)
                if (!prefs.configured || !hasSmsPermission(app)) return@thread
                val (date, id) = prefs.chatCursor()
                val waitUntil = System.currentTimeMillis() + 8_000
                while (System.currentTimeMillis() < waitUntil &&
                    Inbox.chatsAfter(app, date, id, limit = 1).isEmpty()) {
                    Thread.sleep(500)
                }
                drain(app, deadline = System.currentTimeMillis() + 60_000)
            } catch (e: Exception) {
                // The job scheduled above tries again.
            } finally {
                waking.set(false)
            }
        }
    }

    /**
     * Sends the last BACKFILL_DAYS of bank SMS and chat messages with
     * capture_only, so the Mac logs real Canara wording to tune its parser
     * against. Never creates a row and never touches a cursor — pressing it
     * twice only logs the lines twice.
     */
    fun backfill(context: Context) {
        lock.lock()
        try {
            val prefs = Prefs(context)
            if (!prefs.configured) {
                prefs.backfillStatus = "Not paired yet."
                return
            }
            if (!hasSmsPermission(context)) {
                prefs.backfillStatus = "Needs SMS permission first."
                return
            }
            val since = System.currentTimeMillis() - TimeUnit.DAYS.toMillis(RelayRules.BACKFILL_DAYS.toLong())
            val sms = Inbox.backfill(context, since, prefs.senderList, limit = 5000)
                .map { it to "sms" }
            // Chat messages by sender only: reading every chat's text to look for
            // "canara", as the SMS query does, would read friends' messages too.
            val chats = Inbox.chatsSince(context, since / 1000, limit = 5000).mapNotNull { chat ->
                val sender = Inbox.chatSender(context, chat.id)
                if (!RelayRules.isBankSender(sender, prefs.senderList)) return@mapNotNull null
                Sms(chat.id, chat.dateSec * 1000, sender, Inbox.chatText(context, chat.id)) to "rcs"
            }
            val messages = (sms + chats)
                .filter { (m, _) -> m.body.isNotEmpty() && !RelayRules.carriesCredential(m.body) }
                .sortedBy { (m, _) -> m.date }
            val api = Api(prefs)
            var sent = 0
            prefs.backfillStatus = "Sending ${messages.size} messages…"
            for ((message, channel) in messages) {
                val reply = api.sendSms(message, captureOnly = true, channel = channel)
                if (reply.outcome == RelayRules.Outcome.RETRY || reply.outcome == RelayRules.Outcome.STOP) {
                    prefs.backfillStatus = "Stopped after $sent of ${messages.size}: ${reply.description}"
                    return
                }
                sent++
                if (sent % 10 == 0) prefs.backfillStatus = "Sent $sent of ${messages.size}…"
            }
            prefs.backfillStatus = "Sent $sent messages from the last ${RelayRules.BACKFILL_DAYS} days " +
                "for the Mac to log (nothing added to the tracker) · ${stamp(System.currentTimeMillis())}"
        } finally {
            lock.unlock()
        }
    }

    fun stamp(millis: Long): String =
        if (millis == 0L) "never"
        else DateFormat.getDateTimeInstance(DateFormat.MEDIUM, DateFormat.SHORT).format(Date(millis))
}
