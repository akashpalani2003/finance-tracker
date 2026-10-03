package com.akash.smsrelay

import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.ComponentName
import android.content.Context
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/**
 * The three jobs. JobScheduler rather than a service kept alive, because the
 * system runs jobs when the network is up and OxygenOS is far less keen to kill
 * them than a long-running process.
 */
object Jobs {

    private const val SEND = 1
    private const val PERIODIC = 2
    const val BACKFILL = 3

    private fun scheduler(context: Context) =
        context.getSystemService(JobScheduler::class.java)

    private fun builder(context: Context, id: Int) =
        JobInfo.Builder(id, ComponentName(context, RelayJobService::class.java))
            .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)

    /**
     * Drain once, soon. A new SMS asks for a short delay because the default SMS
     * app writes the message to the inbox a moment after the broadcast arrives.
     */
    fun sendSoon(context: Context, delayMs: Long = 10_000) {
        scheduler(context).schedule(builder(context, SEND).setMinimumLatency(delayMs).build())
    }

    /**
     * The safety net: every 15 minutes (Android's minimum), and across reboots.
     * This is what delivers everything that queued while the server was unreachable,
     * within a quarter of an hour of it coming back.
     */
    fun ensurePeriodic(context: Context) {
        if (scheduler(context).getPendingJob(PERIODIC) != null) return
        scheduler(context).schedule(
            builder(context, PERIODIC)
                .setPeriodic(TimeUnit.MINUTES.toMillis(15))
                .setPersisted(true)
                .build()
        )
    }

    fun backfill(context: Context) {
        scheduler(context).schedule(builder(context, BACKFILL).build())
    }
}

class RelayJobService : JobService() {

    override fun onStartJob(params: JobParameters): Boolean {
        thread(name = "relay-job-${params.jobId}") {
            try {
                if (params.jobId == Jobs.BACKFILL) Relay.backfill(this) else Relay.drain(this)
            } finally {
                // Never ask for a reschedule: the periodic job already comes back,
                // and a backoff would only add a second, slower retry loop.
                jobFinished(params, false)
            }
        }
        return true
    }

    override fun onStopJob(params: JobParameters) = false
}
