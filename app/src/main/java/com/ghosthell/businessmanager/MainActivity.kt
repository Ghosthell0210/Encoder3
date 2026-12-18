package com.ghosthell.businessmanager

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.json.JSONArray
import org.json.JSONObject
import java.text.NumberFormat
import java.util.Locale

private val Navy = Color(0xFF14243A)
private val Blue = Color(0xFF356AE6)
private val Canvas = Color(0xFFF4F6FA)
private val Green = Color(0xFF16845B)

data class Product(val name: String, val price: Double, val stock: Int)
data class Sale(val description: String, val amount: Double)

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val prefs = getSharedPreferences("business_manager", MODE_PRIVATE)
        setContent {
            var products by remember { mutableStateOf(loadProducts(prefs.getString("products", "[]") ?: "[]")) }
            var sales by remember { mutableStateOf(loadSales(prefs.getString("sales", "[]") ?: "[]")) }
            var page by remember { mutableStateOf("Inicio") }
            fun saveProducts() { prefs.edit().putString("products", JSONArray().apply { products.forEach { put(JSONObject().put("name", it.name).put("price", it.price).put("stock", it.stock)) } }.toString()).apply() }
            fun saveSales() { prefs.edit().putString("sales", JSONArray().apply { sales.forEach { put(JSONObject().put("description", it.description).put("amount", it.amount)) } }.toString()).apply() }
            MaterialTheme(colorScheme = lightColorScheme(primary = Blue, background = Canvas, surface = Color.White)) {
                Scaffold(
                    containerColor = Canvas,
                    bottomBar = {
                        NavigationBar(containerColor = Color.White) {
                            listOf("Inicio", "Productos", "Ventas", "Más").forEach { item ->
                                NavigationBarItem(
                                    selected = page == item,
                                    onClick = { page = item },
                                    icon = { Icon(when(item) { "Inicio" -> Icons.Default.Home; "Productos" -> Icons.Default.Inventory2; "Ventas" -> Icons.Default.PointOfSale; else -> Icons.Default.Menu }, null) },
                                    label = { Text(item) }
                                )
                            }
                        }
                    }
                ) { padding ->
                    when(page) {
                        "Inicio" -> HomeScreen(products, sales, Modifier.padding(padding), onProducts = { page = "Productos" }, onSales = { page = "Ventas" })
                        "Productos" -> ProductsScreen(products, Modifier.padding(padding), onAdd = { p -> products = products + p; saveProducts() })
                        "Ventas" -> SalesScreen(sales, Modifier.padding(padding), onAdd = { s -> sales = sales + s; saveSales() })
                        else -> MoreScreen(Modifier.padding(padding))
                    }
                }
            }
        }
    }
}

private fun loadProducts(raw: String): List<Product> = runCatching {
    val a = JSONArray(raw); (0 until a.length()).map { val o = a.getJSONObject(it); Product(o.getString("name"), o.getDouble("price"), o.getInt("stock")) }
}.getOrDefault(emptyList())

private fun loadSales(raw: String): List<Sale> = runCatching {
    val a = JSONArray(raw); (0 until a.length()).map { val o = a.getJSONObject(it); Sale(o.getString("description"), o.getDouble("amount")) }
}.getOrDefault(emptyList())

private fun money(value: Double): String = NumberFormat.getCurrencyInstance(Locale.getDefault()).format(value)

@Composable
fun HomeScreen(products: List<Product>, sales: List<Sale>, modifier: Modifier = Modifier, onProducts: () -> Unit, onSales: () -> Unit) {
    val total = sales.sumOf { it.amount }
    LazyColumn(modifier.fillMaxSize().padding(horizontal = 20.dp), contentPadding = PaddingValues(top = 28.dp, bottom = 24.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
        item {
            Text("BUSINESS MANAGER", color = Blue, fontSize = 12.sp, fontWeight = FontWeight.Bold, letterSpacing = 1.5.sp)
            Text("Tu negocio, bajo control.", color = Navy, fontSize = 27.sp, fontWeight = FontWeight.Bold)
            Text("Resumen general", color = Color.Gray, fontSize = 14.sp)
        }
        item {
            Card(colors = CardDefaults.cardColors(containerColor = Navy), shape = RoundedCornerShape(24.dp), modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(22.dp)) {
                    Text("VENTAS REGISTRADAS", color = Color(0xFFB9C8E0), fontSize = 12.sp, fontWeight = FontWeight.Bold)
                    Text(money(total), color = Color.White, fontSize = 30.sp, fontWeight = FontWeight.Bold)
                    Spacer(Modifier.height(12.dp))
                    Text("${sales.size} operaciones guardadas en este dispositivo", color = Color(0xFFD5DEED), fontSize = 13.sp)
                }
            }
        }
        item {
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                StatCard("Productos", products.size.toString(), Icons.Default.Inventory2, Modifier.weight(1f))
                StatCard("Ventas", sales.size.toString(), Icons.Default.PointOfSale, Modifier.weight(1f))
            }
        }
        item { SectionTitle("Accesos rápidos") }
        item {
            QuickCard("Inventario", "Controla productos, precios y existencias", Icons.Default.Inventory2, onProducts)
        }
        item {
            QuickCard("Registrar venta", "Añade una operación al historial", Icons.Default.AddShoppingCart, onSales)
        }
        item {
            Card(colors = CardDefaults.cardColors(containerColor = Color.White), shape = RoundedCornerShape(18.dp)) {
                Row(Modifier.fillMaxWidth().padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                    Icon(Icons.Default.WifiOff, null, tint = Green)
                    Spacer(Modifier.width(12.dp))
                    Column {
                        Text("Modo local", fontWeight = FontWeight.SemiBold, color = Navy)
                        Text("Tus datos se guardan en este teléfono. No necesitas una cuenta.", color = Color.Gray, fontSize = 12.sp)
                    }
                }
            }
        }
    }
}

@Composable
fun StatCard(title: String, value: String, icon: androidx.compose.ui.graphics.vector.ImageVector, modifier: Modifier = Modifier) {
    Card(modifier, colors = CardDefaults.cardColors(containerColor = Color.White), shape = RoundedCornerShape(18.dp)) {
        Column(Modifier.padding(16.dp)) {
            Icon(icon, null, tint = Blue)
            Spacer(Modifier.height(10.dp))
            Text(value, fontSize = 25.sp, fontWeight = FontWeight.Bold, color = Navy)
            Text(title, color = Color.Gray, fontSize = 13.sp)
        }
    }
}

@Composable
fun SectionTitle(title: String) { Text(title, color = Navy, fontSize = 18.sp, fontWeight = FontWeight.Bold) }

@Composable
fun QuickCard(title: String, subtitle: String, icon: androidx.compose.ui.graphics.vector.ImageVector, action: () -> Unit) {
    Card(Modifier.fillMaxWidth().clickable { action() }, colors = CardDefaults.cardColors(containerColor = Color.White), shape = RoundedCornerShape(18.dp)) {
        Row(Modifier.padding(18.dp), verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(46.dp).background(Color(0xFFEAF0FF), RoundedCornerShape(14.dp)), contentAlignment = Alignment.Center) { Icon(icon, null, tint = Blue) }
            Spacer(Modifier.width(14.dp))
            Column(Modifier.weight(1f)) { Text(title, color = Navy, fontWeight = FontWeight.SemiBold); Text(subtitle, color = Color.Gray, fontSize = 12.sp) }
            Icon(Icons.Default.ChevronRight, null, tint = Color.Gray)
        }
    }
}

@Composable
fun ProductsScreen(products: List<Product>, modifier: Modifier = Modifier, onAdd: (Product) -> Unit) {
    var show by remember { mutableStateOf(false) }
    Column(modifier.fillMaxSize().padding(20.dp)) {
        Text("Inventario", fontSize = 27.sp, fontWeight = FontWeight.Bold, color = Navy)
        Text("${products.size} productos registrados", color = Color.Gray)
        Spacer(Modifier.height(16.dp))
        Button(onClick = { show = true }, modifier = Modifier.fillMaxWidth()) { Icon(Icons.Default.Add, null); Spacer(Modifier.width(8.dp)); Text("Añadir producto") }
        Spacer(Modifier.height(12.dp))
        if (products.isEmpty()) EmptyState("Todavía no tienes productos", "Añade tu primer producto para comenzar.")
        else LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            items(products) { p ->
                Card(colors = CardDefaults.cardColors(containerColor = Color.White), shape = RoundedCornerShape(16.dp)) {
                    Row(Modifier.fillMaxWidth().padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) { Text(p.name, fontWeight = FontWeight.SemiBold, color = Navy); Text("Existencias: ${p.stock}", color = Color.Gray, fontSize = 13.sp) }
                        Text(money(p.price), color = Blue, fontWeight = FontWeight.Bold)
                    }
                }
            }
        }
    }
    if (show) ProductDialog(onDismiss = { show = false }, onSave = { onAdd(it); show = false })
}

@Composable
fun ProductDialog(onDismiss: () -> Unit, onSave: (Product) -> Unit) {
    var name by remember { mutableStateOf("") }; var price by remember { mutableStateOf("") }; var stock by remember { mutableStateOf("") }
    AlertDialog(onDismissRequest = onDismiss, title = { Text("Nuevo producto") }, text = {
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            OutlinedTextField(name, { name = it }, label = { Text("Nombre") }, singleLine = true)
            OutlinedTextField(price, { price = it }, label = { Text("Precio") }, singleLine = true)
            OutlinedTextField(stock, { stock = it }, label = { Text("Cantidad disponible") }, singleLine = true)
        }
    }, confirmButton = { TextButton(onClick = { val p = price.replace(",", ".").toDoubleOrNull(); val s = stock.toIntOrNull(); if (name.isNotBlank() && p != null && p >= 0 && s != null && s >= 0) onSave(Product(name.trim(), p, s)) }, enabled = name.isNotBlank() && price.replace(",", ".").toDoubleOrNull() != null && stock.toIntOrNull() != null) { Text("Guardar") } }, dismissButton = { TextButton(onClick = onDismiss) { Text("Cancelar") } })
}

@Composable
fun SalesScreen(sales: List<Sale>, modifier: Modifier = Modifier, onAdd: (Sale) -> Unit) {
    var show by remember { mutableStateOf(false) }
    Column(modifier.fillMaxSize().padding(20.dp)) {
        Text("Ventas", fontSize = 27.sp, fontWeight = FontWeight.Bold, color = Navy)
        Text("Historial de operaciones", color = Color.Gray)
        Spacer(Modifier.height(16.dp))
        Button(onClick = { show = true }, modifier = Modifier.fillMaxWidth()) { Icon(Icons.Default.Add, null); Spacer(Modifier.width(8.dp)); Text("Registrar venta") }
        Spacer(Modifier.height(12.dp))
        if (sales.isEmpty()) EmptyState("Aún no hay ventas", "Registra tu primera venta para verla aquí.")
        else LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            items(sales.reversed()) { sale ->
                Card(colors = CardDefaults.cardColors(containerColor = Color.White), shape = RoundedCornerShape(16.dp)) {
                    Row(Modifier.fillMaxWidth().padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text(sale.description, Modifier.weight(1f), color = Navy, fontWeight = FontWeight.Medium)
                        Text(money(sale.amount), color = Green, fontWeight = FontWeight.Bold)
                    }
                }
            }
        }
    }
    if (show) SaleDialog(onDismiss = { show = false }, onSave = { onAdd(it); show = false })
}

@Composable
fun SaleDialog(onDismiss: () -> Unit, onSave: (Sale) -> Unit) {
    var description by remember { mutableStateOf("") }; var amount by remember { mutableStateOf("") }
    AlertDialog(onDismissRequest = onDismiss, title = { Text("Registrar venta") }, text = {
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            OutlinedTextField(description, { description = it }, label = { Text("Concepto o producto") }, singleLine = true)
            OutlinedTextField(amount, { amount = it }, label = { Text("Importe") }, singleLine = true)
        }
    }, confirmButton = { TextButton(onClick = { val n = amount.replace(",", ".").toDoubleOrNull(); if (description.isNotBlank() && n != null && n >= 0) onSave(Sale(description.trim(), n)) }, enabled = description.isNotBlank() && amount.replace(",", ".").toDoubleOrNull() != null) { Text("Guardar") } }, dismissButton = { TextButton(onClick = onDismiss) { Text("Cancelar") } })
}

@Composable
fun EmptyState(title: String, message: String) {
    Column(Modifier.fillMaxWidth().padding(vertical = 54.dp), horizontalAlignment = Alignment.CenterHorizontally) {
        Icon(Icons.Default.Inbox, null, tint = Color.LightGray, modifier = Modifier.size(42.dp))
        Spacer(Modifier.height(12.dp)); Text(title, fontWeight = FontWeight.SemiBold, color = Navy)
        Text(message, color = Color.Gray, fontSize = 13.sp)
    }
}

@Composable
fun MoreScreen(modifier: Modifier = Modifier) {
    Column(modifier.fillMaxSize().padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text("Más herramientas", fontSize = 27.sp, fontWeight = FontWeight.Bold, color = Navy)
        Text("Módulos previstos para las próximas versiones", color = Color.Gray)
        listOf("Clientes y deudas", "Proveedores", "Gastos y finanzas", "Servicios y encargos", "Estadísticas", "Copias de seguridad").forEach { label ->
            Card(colors = CardDefaults.cardColors(containerColor = Color.White), shape = RoundedCornerShape(16.dp)) {
                Row(Modifier.fillMaxWidth().padding(17.dp), verticalAlignment = Alignment.CenterVertically) {
                    Icon(Icons.Default.Layers, null, tint = Blue); Spacer(Modifier.width(14.dp))
                    Text(label, color = Navy, fontWeight = FontWeight.Medium); Spacer(Modifier.weight(1f))
                    Text("Próximamente", color = Color.Gray, fontSize = 11.sp)
                }
            }
        }
    }
}
