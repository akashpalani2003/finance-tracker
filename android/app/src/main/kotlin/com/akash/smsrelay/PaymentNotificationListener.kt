package com.akash.smsrelay

import android.provider.Telephony
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification

/**
 * Wakes the relay when Google Messages posts a notification, because Canara's
 * verified chat (RCS) messages send no SMS broadcast — without this they'd wait
 * for the 15-minute job.
 *
 * It only ever looks at *which app* posted. Notification text is never read,
 * stored or sent; the message itself is read from the MMS store by
 * [Relay.wakeForChat], and only if its sender is the bank.
 *
 * The name is from version 1, when this also logged Google Pay's notifications
 * (switched off: they were mostly promotions). It keeps the name because Android
 * grants notification access per class — renaming it would silently revoke it.
 */
class PaymentNotificationListener : NotificationListenerService() {

    override fun onListenerConnected() {
        // A (re)connect is a good moment to catch up on anything that arrived
        // while the listener was unbound — after a reboot or an update.
        Relay.wakeForChat(this)
    }

    override fun onNotificationPosted(sbn: StatusBarNotification) {
        val smsApp = Telephony.Sms.getDefaultSmsPackage(this) ?: RelayRules.GOOGLE_MESSAGES
        if (sbn.packageName != smsApp && sbn.packageName != RelayRules.GOOGLE_MESSAGES) return
        Relay.wakeForChat(this)
    }
}
