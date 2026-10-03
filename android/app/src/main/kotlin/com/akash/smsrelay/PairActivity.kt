package com.akash.smsrelay

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import java.time.LocalDate
import java.time.ZoneId

/**
 * Receives the tracker's address and token from scripts/pair_phone.sh, over adb, so
 * a 43-character token never has to be typed on a phone keyboard.
 *
 * The manifest guards this with android.permission.DUMP, which the adb shell
 * holds and no installable app can. Without that guard any app on the phone
 * could send this an intent pointing the relay at its own server — and receive
 * every bank SMS from then on.
 */
class PairActivity : Activity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val prefs = Prefs(this)
        intent.getStringExtra("url")?.let { prefs.url = it }
        intent.getStringExtra("token")?.let { prefs.token = it }
        intent.getStringExtra("senders")?.let { prefs.senders = it }
        prefs.cursor()                  // starts the cursor at "now" if it isn't set yet
        // A one-off catch-up of the bank's chat messages since a date, from adb
        // only. SMS aren't rewound: that would bring back SMS rows he deleted.
        intent.getStringExtra("rcs_since")?.let { day ->
            val start = LocalDate.parse(day).atStartOfDay(ZoneId.systemDefault()).toInstant().toEpochMilli()
            prefs.rewindChatsTo(start)
            Jobs.sendSoon(this, delayMs = 0)
        }
        Jobs.ensurePeriodic(this)
        startActivity(Intent(this, MainActivity::class.java).putExtra(MainActivity.EXTRA_PAIRED, intent.hasExtra("url")))
        finish()
    }
}
