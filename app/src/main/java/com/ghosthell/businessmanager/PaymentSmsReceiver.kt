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
        if (listOf("recibid", "acredit", "transferencia", "transferencia recibida", "ha recibido").none { normalized.contains(it) }) return

        val amounts = Regex("(?<![\\d])(?:\\d{1,3}(?:[ .]\\d{3})+|\\d+)(?:[,.]\\d{1,2})?(?![\\d])")
            .findAll(body)
            .mapNotNull { match ->
                val raw = match.value.replace(" ", "").replace(".", "").replace(",", ".")
                raw.toDoubleOrNull()?.takeIf { it > 0.0 }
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

        val signature = (sender + "|" + body).hashCode().toString()
        val processed = prefs.getStringSet("processed_payment_sms", emptySet())?.toMutableSet() ?: mutableSetOf()
        if (!processed.add(signature)) return

        val index = candidates.single().index
        sales[index] = sales[index].copy(status = "Cobrado por SMS")
        prefs.edit()
            .putString("sales", salesJson(sales).toString())
            .putStringSet("processed_payment_sms", processed)
            .apply()
    }
}
