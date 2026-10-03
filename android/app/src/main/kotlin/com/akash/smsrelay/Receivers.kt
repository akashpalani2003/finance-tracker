package com.akash.smsrelay

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.provider.Telephony
import kotlin.concurrent.thread

/**
 * A new SMS. Declared in the manifest, so Android starts the app for it even
 * when nothing is running.
 *
 * It tries to deliver straight away, because jobs are deferred while the phone
 * dozes in a pocket and "as soon as the money leaves" is the point. That try
 * has a hard budget — a receiver gets killed if it dawdles — and a job is
 * scheduled first either way, so a slow or unreachable server costs nothing but
 * time.
 */
class SmsReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Telephony.Sms.Intents.SMS_RECEIVED_ACTION) return
        val prefs = Prefs(context)
        val sender = try {
            Telephony.Sms.Intents.getMessagesFromIntent(intent)?.firstOrNull()?.originatingAddress
        } catch (e: RuntimeException) {
            null
        }
        // A friend's message isn't the relay's business, not even to wake up for.
        if (sender != null && !RelayRules.isBankSender(sender, prefs.senderList)) return

        Jobs.sendSoon(context)
        if (!prefs.configured || !Relay.hasSmsPermission(context)) return

        val pending = goAsync()
        thread(name = "relay-sms") {
            try {
                val deadline = System.currentTimeMillis() + BUDGET_MS
                // The SMS app writes the message to the inbox a moment after this
                // broadcast; wait for it rather than sending from the broadcast,
                // so there is one path into the server and one id per message.
                val (date, id) = prefs.cursor()
                while (System.currentTimeMillis() < deadline - SEND_RESERVE_MS &&
                    Inbox.after(context, date, id, prefs.senderList, limit = 1).isEmpty()) {
                    Thread.sleep(400)
                }
                Relay.drain(context, deadline, Api(prefs, connectTimeoutMs = 3_000, readTimeoutMs = 4_000))
            } catch (e: Exception) {
                // The job scheduled above will try again.
            } finally {
                pending.finish()
            }
        }
    }

    private companion object {
        const val BUDGET_MS = 8_500L
        const val SEND_RESERVE_MS = 4_000L
    }
}

/** Reboots and app updates: make sure the periodic job exists, and catch up. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED && intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        if (intent.action == Intent.ACTION_MY_PACKAGE_REPLACED) Prefs(context).dropNotificationCapture(context)
        Jobs.ensurePeriodic(context)
        Jobs.sendSoon(context, delayMs = 30_000)
    }
}
