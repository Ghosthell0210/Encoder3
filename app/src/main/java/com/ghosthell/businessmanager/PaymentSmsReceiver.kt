package com.ghosthell.businessmanager

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.provider.Telephony
import org.json.JSONArray
import java.util.Locale

class PaymentSmsReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Telephony.Sms.Intents.SMS_RECEIVED_ACTION) return
        val messages = runCatching { Telephony.Sms.Intents.getMessagesFromIntent(intent).toList() }.getOrDefault(emptyList())
        if (messages.isEmpty()) return

        val sender = messages.firstOrNull()?.originatingAddress?.trim().orEmpty()
        if (!sender.equals("PAGOxMOVIL", ignoreCase = true)) return

        val body = messages.joinToString(" ") { it.messageBody.orEmpty() }
        val normalized = body.lowercase(Locale.ROOT)
        val paymentNotice = listOf("transferencia", "recargado", "recarga", "acredit", "recibid").any { normalized.contains(it) }
        if (!paymentNotice) return

        // Only read amounts explicitly followed by CUP. This avoids treating phone,
        // account, transaction ID or date numbers as the payment amount.
        val amountMatches = Regex("(?i)([0-9][0-9., ]*)\\s*CUP\\b").findAll(body)
        val amounts = amountMatches.mapNotNull { match ->
            parseCupAmount(match.groupValues[1])
        }.toSet()
        if (amounts.isEmpty()) return

        val prefs = context.getSharedPreferences("business_manager", Context.MODE_PRIVATE)
        val raw = prefs.getString("sales", "[]") ?: "[]"
        val sales = loadSales(raw).toMutableList()
        val candidates = sales.withIndex().filter { (_, sale) ->
            sale.payment == "Transferencia" &&
                sale.status == "Pendiente de transferencia" &&
                amounts.any { kotlin.math.abs(it - sale.total) < 0.005 }
        }
        // Never assign a payment automatically when more than one pending sale has that amount.
        if (candidates.size != 1) return

        val transactionId = Regex("(?i)(?:Nro\\.?\\s*Transacci[oó]n|Id\\s*Transacci[oó]n)\\s*:?\\s*([A-Z0-9]+)")
            .find(body)?.groupValues?.getOrNull(1)
        val signature = transactionId ?: (sender + "|" + body).hashCode().toString()
        val processed = prefs.getStringSet("processed_payment_sms", emptySet())?.toMutableSet() ?: mutableSetOf()
        if (!processed.add(signature)) return

        val index = candidates.single().index
        sales[index] = sales[index].copy(status = "Cobrado por SMS")
        prefs.edit()
            .putString("sales", salesJson(sales).toString())
            .putStringSet("processed_payment_sms", processed)
            .apply()
    }

    private fun parseCupAmount(raw: String): Double? {
        var value = raw.replace(" ", "")
        if (value.isBlank()) return null
        val lastDot = value.lastIndexOf('.')
        val lastComma = value.lastIndexOf(',')
        val decimalIndex = maxOf(lastDot, lastComma)
        if (lastDot >= 0 && lastComma >= 0) {
            val decimalSeparator = value[decimalIndex]
            val groupingSeparator = if (decimalSeparator == '.') ',' else '.'
            value = value.replace(groupingSeparator.toString(), "")
            if (decimalSeparator == ',') value = value.replace(',', '.')
        } else if (decimalIndex >= 0) {
            val decimals = value.length - decimalIndex - 1
            if (decimals in 1..2) {
                value = value.replace(',', '.')
            } else {
                value = value.replace(".", "").replace(",", "")
            }
        }
        return value.toDoubleOrNull()?.takeIf { it > 0.0 }
    }
}
