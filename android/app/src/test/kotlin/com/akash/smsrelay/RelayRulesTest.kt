package com.akash.smsrelay

import com.akash.smsrelay.RelayRules.Outcome
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class RelayRulesTest {

    private val reply = """{"status": "created", "template": "amount_of"}"""

    // --- what a server reply means for the cursor -------------------------------

    @Test fun `every kind of accepted message moves the cursor`() {
        for (status in listOf("created", "captured", "ignored", "duplicate")) {
            assertEquals(Outcome.ADVANCE, RelayRules.classify(200, """{"status": "$status"}"""))
        }
    }

    @Test fun `no connection means try again later`() {
        assertEquals(Outcome.RETRY, RelayRules.classify(null, "timeout"))
    }

    @Test fun `a sleeping Mac behind tailscale serve is retried`() {
        assertEquals(Outcome.RETRY, RelayRules.classify(502, "Bad Gateway"))
        assertEquals(Outcome.RETRY, RelayRules.classify(504, ""))
    }

    @Test fun `setup problems stop rather than skip`() {
        // Skipping on any of these would advance past every waiting message.
        assertEquals(Outcome.STOP, RelayRules.classify(403, """{"detail": "bad token"}"""))
        assertEquals(Outcome.STOP, RelayRules.classify(404, """{"detail": "Not Found"}"""))
        assertEquals(Outcome.STOP, RelayRules.classify(405, ""))
        assertEquals(Outcome.STOP, RelayRules.classify(503, """{"detail": "SMS ingest is off"}"""))
    }

    @Test fun `a 200 that isn't the tracker stops`() {
        assertEquals(Outcome.STOP, RelayRules.classify(200, "<html>Sign in to Wi-Fi</html>"))
        assertEquals(Outcome.STOP, RelayRules.classify(200, null))
    }

    @Test fun `only a refused message is skipped`() {
        assertEquals(Outcome.SKIP, RelayRules.classify(422, """{"detail": []}"""))
        assertEquals(Outcome.SKIP, RelayRules.classify(400, ""))
        assertEquals(Outcome.SKIP, RelayRules.classify(413, ""))
    }

    @Test fun `rate limits and request timeouts are retried`() {
        assertEquals(Outcome.RETRY, RelayRules.classify(429, ""))
        assertEquals(Outcome.RETRY, RelayRules.classify(408, ""))
    }

    // --- what may leave the phone ----------------------------------------------

    @Test fun `an OTP never leaves the phone`() {
        assertTrue(RelayRules.carriesCredential("123456 is your OTP for Canara Bank net banking login."))
        assertTrue(RelayRules.carriesCredential(null, "Your One Time Password is 4821"))
        assertTrue(RelayRules.carriesCredential("Google Pay", "482913 is your verification code"))
    }

    @Test fun `a debit alert is not mistaken for a credential`() {
        assertFalse(RelayRules.carriesCredential(
            "An amount of INR 250.00 has been DEBITED to your account XXX1234 on 01/07/2026 " +
                "towards UPI/DR/551912345678/ZOMATO LTD. Total Avail.bal INR 12,345.67 - Canara Bank"))
        assertFalse(RelayRules.carriesCredential("Paid ₹120 to Chai Point", "HOTPOT FOODS")) // OTP inside a word
    }

    @Test fun `bank senders match through rotating prefixes and suffixes`() {
        val senders = listOf("CANBNK")
        assertTrue(RelayRules.isBankSender("AD-CANBNK", senders))
        assertTrue(RelayRules.isBankSender("jd-canbnk-s", senders))
        assertFalse(RelayRules.isBankSender("VM-HDFCBK", senders))
        assertFalse(RelayRules.isBankSender("+919876543210", senders))
        assertFalse(RelayRules.isBankSender(null, senders))
    }

    @Test fun `the chat agent matches Canara Bank as he typed it`() {
        val senders = RelayRules.splitList(RelayRules.DEFAULT_SENDERS)
        assertTrue(RelayRules.isBankSender("canara_bank_rl0i4xa6_agent@rbm.goog", senders))
        assertTrue(RelayRules.isBankSender("AD-CANBNK-S", senders))
        // The chat agent needs its own entry: CANBNK alone doesn't reach it.
        assertFalse(RelayRules.isBankSender("canara_bank_rl0i4xa6_agent@rbm.goog", listOf("CANBNK")))
        assertFalse(RelayRules.isBankSender("zepto_e9e2vszq_agent@rbm.goog", senders))
    }

    @Test fun `a blank or punctuation-only sender entry matches nothing`() {
        assertFalse(RelayRules.isBankSender("VM-HDFCBK", listOf("", " - ")))
    }

    @Test fun `a chat message missing its parts is waited for, then given up on`() {
        assertTrue(RelayRules.chatNotReadyYet(missingParts = true, ageMs = 5_000))
        assertFalse(RelayRules.chatNotReadyYet(missingParts = true, ageMs = RelayRules.CHAT_SETTLE_MS))
        assertFalse(RelayRules.chatNotReadyYet(missingParts = false, ageMs = 5_000))
    }

    // --- small parsing ----------------------------------------------------------

    @Test fun `lists split on commas and newlines and drop blanks`() {
        assertEquals(listOf("CANBNK", "CNRBNK"), RelayRules.splitList(" CANBNK ,\nCNRBNK,, "))
        assertEquals(emptyList<String>(), RelayRules.splitList(null))
    }

    @Test fun `urls are normalised`() {
        assertEquals("https://mac.tail1234.ts.net", RelayRules.normalizeUrl(" https://mac.tail1234.ts.net/ "))
        assertEquals("https://mac.tail1234.ts.net", RelayRules.normalizeUrl("mac.tail1234.ts.net"))
        assertEquals("", RelayRules.normalizeUrl(""))
    }

    @Test fun `problems are described in words`() {
        assertTrue(RelayRules.describe(null, null).contains("Tailscale"))
        assertTrue(RelayRules.describe(403, "").contains("token"))
    }
}
