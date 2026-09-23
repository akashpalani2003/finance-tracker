package com.akash.smsrelay

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.app.DatePickerDialog
import android.content.ComponentName
import android.content.Intent
import android.graphics.Typeface
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.text.InputType
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import java.text.DateFormat
import java.util.Calendar
import kotlin.concurrent.thread

/**
 * The relay's one screen: is it paired, is anything stuck, and the few buttons
 * that matter. Everything else happens in the background.
 */
class MainActivity : Activity() {

    private lateinit var prefs: Prefs
    private lateinit var status: TextView
    private lateinit var setup: TextView
    private lateinit var grantSms: Button
    private lateinit var urlField: EditText
    private lateinit var tokenField: EditText
    private lateinit var sendersField: EditText
    private val handler = Handler(Looper.getMainLooper())
    private val ticker = object : Runnable {
        override fun run() {
            render()
            handler.postDelayed(this, 2_000)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = Prefs(this)
        prefs.cursor()
        Jobs.ensurePeriodic(this)
        prefs.dropNotificationCapture(this)
        setContentView(buildLayout())
        if (intent.getBooleanExtra(EXTRA_PAIRED, false)) toast("Paired with ${prefs.url}")
    }

    override fun onResume() {
        super.onResume()
        fillFields()
        handler.post(ticker)
        // Opening the app is a catch-up in its own right, and it clears a problem
        // that has since been fixed — a permission granted in Settings, say.
        thread { Relay.drain(this) }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        thread { Relay.drain(this) }
    }

    override fun onPause() {
        super.onPause()
        handler.removeCallbacks(ticker)
    }

    // --- layout ----------------------------------------------------------------

    private fun buildLayout(): View {
        val column = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            val pad = dp(18)
            setPadding(pad, pad, pad, pad)
        }
        column.addView(TextView(this).apply {
            text = "SMS Relay"
            textSize = 24f
            setTypeface(typeface, Typeface.BOLD)
        })
        column.addView(caption("Sends each Canara Bank SMS and chat message to your finance tracker as it " +
            "arrives. If the Mac is asleep, messages wait on the phone and go across when it wakes."))

        setup = body().also { column.addView(it) }
        grantSms = button("Allow reading bank SMS") {
            requestPermissions(arrayOf(Manifest.permission.RECEIVE_SMS, Manifest.permission.READ_SMS), 1)
        }.also { column.addView(it) }
        column.addView(button("Notification access (makes Canara chat messages instant)") {
            startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
        })
        column.addView(button("Stop battery optimisation") { askToIgnoreBatteryOptimisation() })
        column.addView(button("App info (restricted settings, auto-launch)") {
            startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")))
        })

        column.addView(heading("Status"))
        status = body().also { column.addView(it) }
        column.addView(button("Send now") {
            thread { Relay.drain(this) }
            toast("Sending…")
        })
        column.addView(button("Test connection") { testConnection() })

        column.addView(heading("History"))
        column.addView(button("Send last ${RelayRules.BACKFILL_DAYS} days for parser tuning") { confirmBackfill() })
        column.addView(caption("The Mac only logs these, to learn the bank's real wording. Nothing is added to the tracker."))
        column.addView(button("Resend from a date…") { pickResendDate() })
        column.addView(caption("Sends every bank SMS and chat message since that day again. The Mac ignores ones it already has."))

        column.addView(heading("Settings"))
        urlField = field("Tracker address (https://…ts.net)", InputType.TYPE_TEXT_VARIATION_URI).also { column.addView(it) }
        tokenField = field("Token", InputType.TYPE_TEXT_VARIATION_PASSWORD).also { column.addView(it) }
        sendersField = field("Bank sender ids, comma-separated", InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS).also { column.addView(it) }
        column.addView(button("Save settings") { saveFields() })

        return ScrollView(this).apply {
            // Android 15 draws apps edge to edge; without this the title sits under
            // the status bar and the last field under the gesture bar.
            fitsSystemWindows = true
            addView(column)
        }
    }

    private fun fillFields() {
        urlField.setText(prefs.url)
        tokenField.setText(prefs.token)
        sendersField.setText(prefs.senders)
    }

    private fun saveFields() {
        prefs.url = urlField.text.toString()
        prefs.token = tokenField.text.toString()
        prefs.senders = sendersField.text.toString()
        fillFields()
        toast("Saved")
    }

    // --- status ----------------------------------------------------------------

    private fun render() {
        val smsGranted = Relay.hasSmsPermission(this)
        grantSms.visibility = if (smsGranted) View.GONE else View.VISIBLE
        setup.text = listOf(
            if (prefs.configured) "✓ Paired with ${prefs.url}" else "✗ Not paired — run scripts/pair_phone.sh on the Mac",
            if (smsGranted) "✓ Can read bank SMS"
            else "✗ Can't read SMS yet. If Android says \"Restricted setting\", open App info → ⋮ → Allow restricted settings first.",
            if (notificationAccess()) "✓ Notification access on — Canara's chat messages go across instantly"
            else "– Notification access off — Canara's chat messages wait for the 15-minute check",
            if (ignoringBatteryOptimisation()) "✓ Battery optimisation off"
            else "✗ Battery optimisation on — OxygenOS may stop the relay. Also turn on Auto-launch in App info.",
        ).joinToString("\n")

        thread {
            val (date, id) = prefs.cursor()
            val waitingSms = if (smsGranted) runCatching {
                Inbox.countAfter(this, date, id, prefs.senderList)
            }.getOrDefault(0) else 0
            val (chatDate, chatId) = prefs.chatCursor()
            val waitingChats = if (smsGranted) runCatching {
                Inbox.bankChatCountAfter(this, chatDate, chatId, prefs.senderList)
            }.getOrDefault(0) else 0
            val lines = mutableListOf(
                "Last check: ${Relay.stamp(prefs.lastCheckAt)}",
                "Delivered: ${prefs.deliveredCount} messages (last ${Relay.stamp(prefs.lastDeliveredAt)})",
                "Waiting: $waitingSms bank SMS, $waitingChats bank chat messages",
            )
            if (prefs.lastError.isNotEmpty()) lines += "Problem (${Relay.stamp(prefs.lastErrorAt)}): ${prefs.lastError}"
            if (prefs.backfillStatus.isNotEmpty()) lines += "History: ${prefs.backfillStatus}"
            runOnUiThread { status.text = lines.joinToString("\n") }
        }
    }

    private fun notificationAccess(): Boolean {
        val enabled = Settings.Secure.getString(contentResolver, "enabled_notification_listeners").orEmpty()
        val me = ComponentName(this, PaymentNotificationListener::class.java)
        return enabled.split(':').any { ComponentName.unflattenFromString(it) == me }
    }

    private fun ignoringBatteryOptimisation() =
        getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(packageName)

    @SuppressLint("BatteryLife")
    private fun askToIgnoreBatteryOptimisation() {
        // A sideloaded relay is exactly the case this permission exists for: it
        // has to wake for a bank SMS while the phone sits idle in a pocket.
        startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName")))
    }

    // --- actions ---------------------------------------------------------------

    private fun testConnection() {
        saveFields()
        toast("Testing…")
        thread {
            val reply = Api(prefs).test()
            val message = if (reply.outcome == RelayRules.Outcome.ADVANCE)
                "Connected — the Mac accepted the token." else reply.description
            runOnUiThread {
                AlertDialog.Builder(this).setTitle("Test connection").setMessage(message)
                    .setPositiveButton("OK", null).show()
            }
        }
    }

    private fun confirmBackfill() {
        AlertDialog.Builder(this)
            .setTitle("Send history for tuning?")
            .setMessage("Every SMS and chat message from the bank in the last ${RelayRules.BACKFILL_DAYS} days goes to the Mac, " +
                "which only writes them to its capture log. OTPs never leave the phone, and nothing is added to the tracker.")
            .setPositiveButton("Send") { _, _ ->
                prefs.backfillStatus = "Queued…"
                Jobs.backfill(this)
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun pickResendDate() {
        val today = Calendar.getInstance()
        DatePickerDialog(this, { _, year, month, day ->
            val start = Calendar.getInstance().apply {
                clear()
                set(year, month, day)
            }
            AlertDialog.Builder(this)
                .setTitle("Resend from ${DateFormat.getDateInstance(DateFormat.MEDIUM).format(start.time)}?")
                .setMessage("Bank SMS and chat messages from that day onwards will be sent again. Ones the Mac already has are ignored; " +
                    "new ones are added to the tracker, held for your ✓ while sms_review_all is on.")
                .setPositiveButton("Resend") { _, _ ->
                    prefs.rewindTo(start.timeInMillis)
                    Jobs.sendSoon(this, delayMs = 0)
                    toast("Resending…")
                }
                .setNegativeButton("Cancel", null)
                .show()
        }, today.get(Calendar.YEAR), today.get(Calendar.MONTH), today.get(Calendar.DAY_OF_MONTH))
            .apply { datePicker.maxDate = System.currentTimeMillis() }
            .show()
    }

    // --- small view helpers ----------------------------------------------------

    private fun dp(value: Int) = (value * resources.displayMetrics.density).toInt()

    private fun heading(text: String) = TextView(this).apply {
        this.text = text
        textSize = 18f
        setTypeface(typeface, Typeface.BOLD)
        setPadding(0, dp(20), 0, dp(6))
    }

    private fun body() = TextView(this).apply {
        textSize = 15f
        setPadding(0, dp(8), 0, dp(8))
        setLineSpacing(0f, 1.2f)
    }

    private fun caption(text: String) = TextView(this).apply {
        this.text = text
        textSize = 13f
        alpha = 0.7f
        setPadding(0, dp(2), 0, dp(10))
    }

    private fun button(label: String, onClick: () -> Unit) = Button(this).apply {
        text = label
        isAllCaps = false
        setOnClickListener { onClick() }
    }

    private fun field(hint: String, variation: Int) = EditText(this).apply {
        this.hint = hint
        inputType = InputType.TYPE_CLASS_TEXT or variation
        isSingleLine = true
    }

    private fun toast(text: String) = Toast.makeText(this, text, Toast.LENGTH_SHORT).show()

    companion object {
        const val EXTRA_PAIRED = "paired"
    }
}
