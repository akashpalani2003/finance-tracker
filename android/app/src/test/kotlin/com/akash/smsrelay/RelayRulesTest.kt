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

    @Test fun `a server whose tracker is down is retried`() {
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
        for (message in TRANSACTIONS) assertFalse(message, RelayRules.carriesCredential(message))
    }

    // The same fictional samples as backend/tests/test_parser.py: the shape of
    // real Canara messages, with every name, number and balance invented.
    private val UPI_DEBIT = "Dear Customer, Acct XXX123 Dr. INR 1,031.00 on 23/06/26 to Amazon India; " +
        "UPI: 617400000072; Bal INR 84,230.15.Not you?SMS BLOCKUPI to 9901771222-CanaraBank"
    private val UPI_CREDIT = "Dear Customer, Acct XXX123 credited with INR 625.00 on 05/08/26 from RAVI KUMAR .K; " +
        "UPI:621700000095; Bal INR 1,05,772.40-CanaraBank"
    private val UPI_PAID = "Rs.100.00 paid thru A/C XX1123 on 16-6-26 17:51:33 to RAVI  KUMAR, " +
        "UPI Ref 653300000008. If not done, SMS BLOCKUPI to 9901771222.-Canara Bank"
    private val NEFT_SALARY = "An amount of INR 98,750.00 has been credited to XXX123 on 31/08/2026 towards NEFT " +
        "by Sender ACME RESEARCH PAYROLL, IFSC ABCD0000001, Sender A/c XXXX1111, Example Bank, " +
        "Mumbai Br, UTR ABCDH00050000087, Total Avail. Bal INR 245310.75- Canara Bank"
    private val DEBIT_NO_PAYEE = "An amount of INR 2,450.00 has been DEBITED to your account XXX123 on 16/06/2026. " +
        "Total Avail.bal INR 61,204.35.Dial 1930 to report cyber fraud - Canara Bank"
    private val TRANSACTIONS = listOf(UPI_DEBIT, UPI_CREDIT, UPI_PAID, NEFT_SALARY, DEBIT_NO_PAYEE)

    private val DCB_DEBIT = "INR 1031.00 debited DCB a/c 1123; to SWIGGY INSTAMART; UPI 617400000072. " +
        "Not you? Call 04068157777 or SMS BLOCKUPI 9821878789. Bal INR 84230.15"
    private val DCB_CREDIT = "INR 625.00 credited to your DCB Bank a/c 1123 from UPI ID anandkumar105@oksbi. " +
        "UPI ref. 621700000095. Available balance INR 92415.60."
    private val DCB_MANDATE =
        "Your DCB Bank account was debited with Rs. 99.00 on 16-Jun-2026 for Google Play. 653300000008."
    private val DCB_TRANSACTIONS = listOf(DCB_DEBIT, DCB_CREDIT, DCB_MANDATE)

    private val NOT_TRANSACTIONS = listOf(
        "UPI biometric authentication enabled for DCB Bank a/c **1123. You may make PIN-less UPI " +
            "payments. Not you? Pls call 040-68157777 or SMS BLOCKUPI to 9821878789.",
        "Dear customer, you have initiated adding DCB Bank account in okicici UPI app. Not you? " +
            "Please contact Customer Care 040-68157777.",
        "Earn attractive interest rate up to 7.75% p.a. on DCB Fixed Deposit. Give DCB Bank a " +
            "missed call on 7097299672. T&C apply.",
        "SECURITY ALERT: You have logged in to Net Banking on 01.07.26 09:15:22. If not you, " +
            "to lock IB services, SMS LOCKIBU <USERID> to 7799735705. -Canara Bank",
        "MB Passcode reset successful @Canara ai1 on 12-08-2026 at 18:40:11. If not you, " +
            "send SUSPECT to 56161. Helpline 1800 1030.-Canara Bank.",
        "Dear Customer, reset MPIN request @Canara ai1 has been failed due to 12-08-2026 on " +
            "18:40:45. If not you, send SUSPECT to 56161. Helpline 1800 1030.-Canara Bank",
        "MPIN changed successfully @Canara ai1 on 12-08-2026 at 18:41:03. If not you, send " +
            "SUSPECT to 56161. Helpline 1800 1030.-Canara Bank.",
        "You've entered incorrect login Passcode 1 times @Canara ai1. Please reset using Forgot " +
            "Passcode on login screen. If not you, send SUSPECT to 56161.-Canara Bank.",
        "123456 is your OTP for Canara Bank net banking login. Do not share it with anyone.",
        "Use OTP 482913 to authorise INR 1,500.00 paid to AMAZON. Do not share it with anyone.",
        "Get a pre-approved personal loan up to Rs.5,00,000. Apply now! - Canara Bank",
        "",
    )

    @Test fun `only money movements leave the phone`() {
        for (message in TRANSACTIONS) assertTrue(message, RelayRules.mayLeavePhone(message))
        for (message in NOT_TRANSACTIONS) assertFalse(message, RelayRules.mayLeavePhone(message))
        assertFalse(RelayRules.mayLeavePhone(null))
    }

    @Test fun `a payment OTP stays on the phone even though it names an amount`() {
        val otp = "Use OTP 482913 to authorise INR 1,500.00 paid to AMAZON. Do not share it with anyone."
        assertTrue(RelayRules.isMoneyMovement(otp))
        assertFalse(RelayRules.mayLeavePhone(otp))
    }

    // --- what is taken out before it leaves -------------------------------------

    @Test fun `redaction matches the server's, character for character`() {
        // Pinned to backend parser.redact on the same samples, so the server's
        // second pass changes nothing and both sides hash the same text.
        assertEquals(
            "Dear Customer, Acct XXX*** Dr. INR 1,031.00 on 23/06/26 to Amazon India; " +
                "UPI: 617400000072; Bal ****.Not you?SMS BLOCKUPI to 9901771222-CanaraBank",
            RelayRules.redact(UPI_DEBIT))
        assertEquals(
            "An amount of INR 98,750.00 has been credited to XXX*** on 31/08/2026 towards NEFT by Sender " +
                "ACME RESEARCH PAYROLL, IFSC ABCD0000001, Sender A/c XXXX****, Example Bank, Mumbai Br, " +
                "UTR ABCDH00050000087, Bal ****- Canara Bank",
            RelayRules.redact(NEFT_SALARY))
        assertEquals(
            "An amount of INR 2,450.00 has been DEBITED to your account XXX*** on 16/06/2026. " +
                "Bal ****.Dial 1930 to report cyber fraud - Canara Bank",
            RelayRules.redact(DEBIT_NO_PAYEE))
        assertEquals(
            "Rs.100.00 paid thru A/C XX**** on 16-6-26 17:51:33 to RAVI KUMAR, " +
                "UPI Ref 653300000008. If not done, SMS BLOCKUPI to 9901771222.-Canara Bank",
            RelayRules.redact(UPI_PAID))
    }

    @Test fun `no balance or account digits survive, and the rest does`() {
        for (message in TRANSACTIONS) {
            val redacted = RelayRules.redact(message)
            for (secret in listOf("84,230.15", "1,05,772.40", "245310.75", "61,204.35", "XXX123", "XX1123", "XXXX1111")) {
                assertFalse("$secret in $redacted", redacted.contains(secret))
            }
            assertEquals(redacted, RelayRules.redact(redacted))   // idempotent
            assertTrue(RelayRules.mayLeavePhone(redacted))        // still recognisably money
        }
        val upi = RelayRules.redact(UPI_DEBIT)
        assertTrue(upi.contains("INR 1,031.00") && upi.contains("Amazon India") && upi.contains("617400000072"))
    }

    @Test fun `DCB alerts leave the phone without balance or account digits`() {
        // The same strings backend parser.redact produces from these samples.
        assertEquals(
            "INR 1031.00 debited DCB a/c ****; to SWIGGY INSTAMART; UPI 617400000072. " +
                "Not you? Call 04068157777 or SMS BLOCKUPI 9821878789 Bal ****",
            RelayRules.redact(DCB_DEBIT))
        assertEquals(
            "INR 625.00 credited to your DCB Bank a/c **** from UPI ID anandkumar105@oksbi. " +
                "UPI ref. 621700000095. Bal ****.",
            RelayRules.redact(DCB_CREDIT))
        for (message in DCB_TRANSACTIONS) {
            assertTrue(message, RelayRules.mayLeavePhone(message))
            val redacted = RelayRules.redact(message)
            assertEquals(redacted, RelayRules.redact(redacted))
            assertTrue(RelayRules.mayLeavePhone(redacted))
        }
    }

    @Test fun `DCB's SMS headers match what pairing sets`() {
        val senders = RelayRules.splitList("DCBANK,DCBBNK")
        for (id in listOf("AD-DCBANK-T", "VD-DCBANK-S", "JM-DCBBNK-S")) assertTrue(id, RelayRules.isBankSender(id, senders))
        assertFalse(RelayRules.isBankSender("AD-CANBNK-S", senders))
    }

    @Test fun `other balance wordings are caught too`() {
        assertEquals("Paid INR 50.00 to X. Bal ****", RelayRules.redact("Paid INR 50.00 to X. Avl Bal: INR 9,999.00"))
        assertEquals("Bal ****", RelayRules.redact("Available balance is Rs. 1,234.50"))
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
        assertEquals("https://203.0.113.10", RelayRules.normalizeUrl(" https://203.0.113.10/ "))
        assertEquals("https://203.0.113.10", RelayRules.normalizeUrl("203.0.113.10"))
        assertEquals("https://mac.tail1234.ts.net", RelayRules.normalizeUrl("mac.tail1234.ts.net"))
        assertEquals("", RelayRules.normalizeUrl(""))
    }

    @Test fun `problems are described in words`() {
        assertTrue(RelayRules.describe(null, null).contains("server"))
        assertTrue(RelayRules.describe(403, "").contains("token"))
        assertTrue(RelayRules.describe(502, "").contains("retry"))
    }
}
