package com.ghosthell.businessmanager

import android.os.Bundle
import android.Manifest
import android.content.pm.PackageManager
import androidx.core.app.ActivityCompat
import android.net.Uri
import android.graphics.BitmapFactory
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.json.JSONArray
import org.json.JSONObject
import java.text.NumberFormat
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.UUID

private val Navy = Color(0xFF14243A)
private val Blue = Color(0xFF356AE6)
private val Canvas = Color(0xFFF3F6FB)
private val Green = Color(0xFF16845B)
private val Muted = Color(0xFF718096)

data class Product(val id:String, val name:String, val price:Double, val buyPrice:Double, val stock:Int, val category:String)
data class SaleLine(val productId:String, val name:String, val quantity:Int, val unitPrice:Double, val unitCost:Double)
data class Sale(val id:String, val date:Long, val lines:List<SaleLine>, val total:Double, val profit:Double, val payment:String, val note:String, val status:String = "Pagada")

class MainActivity : ComponentActivity() {
    private val dataRefresh = mutableIntStateOf(0)
    override fun onResume() { super.onResume(); dataRefresh.intValue++ }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val prefs = getSharedPreferences("business_manager", MODE_PRIVATE)
        setContent {
            var products by remember { mutableStateOf(loadProducts(prefs.getString("products","[]") ?: "[]")) }
            var sales by remember { mutableStateOf(loadSales(prefs.getString("sales","[]") ?: "[]")) }
            val refreshVersion = dataRefresh.intValue
            LaunchedEffect(refreshVersion) {
                products = loadProducts(prefs.getString("products","[]") ?: "[]")
                sales = loadSales(prefs.getString("sales","[]") ?: "[]")
            }
            var page by remember { mutableStateOf("Inicio") }
            var qrUri by remember { mutableStateOf(prefs.getString("payment_qr", null)) }
            var paymentName by remember { mutableStateOf(prefs.getString("payment_name", "") ?: "") }
            var smsAllowed by remember { mutableStateOf(ActivityCompat.checkSelfPermission(this@MainActivity,Manifest.permission.RECEIVE_SMS)==PackageManager.PERMISSION_GRANTED) }
            val smsPermissionLauncher=rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()){ granted->smsAllowed=granted }
            fun saveProducts() { prefs.edit().putString("products", productsJson(products).toString()).apply() }
            fun saveSales() { prefs.edit().putString("sales", salesJson(sales).toString()).apply() }
            MaterialTheme(colorScheme = lightColorScheme(primary=Blue, secondary=Navy, background=Canvas, surface=Color.White)) {
                Scaffold(containerColor=Canvas, bottomBar={
                    NavigationBar(containerColor=Color.White) {
                        listOf("Inicio","Productos","Ventas","Más").forEach { item ->
                            NavigationBarItem(selected=page==item, onClick={page=item},
                                icon={ Icon(when(item){"Inicio"->Icons.Default.Home;"Productos"->Icons.Default.Inventory2;"Ventas"->Icons.Default.PointOfSale;else->Icons.Default.Menu},null) },
                                label={Text(item)})
                        }
                    }
                }) { padding ->
                    when(page) {
                        "Inicio" -> HomeScreen(products,sales,Modifier.padding(padding),{page="Productos"},{page="Ventas"})
                        "Estadísticas" -> StatisticsScreen(products,sales,Modifier.padding(padding))
                        "Productos" -> ProductsScreen(products,Modifier.padding(padding),
                            onAdd={p->products=products+p;saveProducts()},
                            onUpdate={p->products=products.map{if(it.id==p.id)p else it};saveProducts()},
                            onDelete={id->products=products.filterNot{it.id==id};saveProducts()})
                        "Ventas" -> SalesScreen(products,sales,qrUri,paymentName,Modifier.padding(padding),onSave={sale,updated->sales=sales+sale;products=updated;saveSales();saveProducts()},onMarkPaid={id->sales=sales.map{if(it.id==id)it.copy(status="Pagada")else it};saveSales()},onCancelSale={id->val sale=sales.find{it.id==id};if(sale!=null){products=products.map{p->val returned=sale.lines.filter{it.productId==p.id}.sumOf{it.quantity};if(returned>0)p.copy(stock=p.stock+returned)else p};sales=sales.map{if(it.id==id)it.copy(status="Cancelada")else it};saveProducts();saveSales()}})
                        else -> MoreScreen(products,sales,qrUri,paymentName,Modifier.padding(padding),
                            onRestore={p,s->products=p;sales=s;saveProducts();saveSales()},
                            onQr={uri->qrUri=uri;prefs.edit().putString("payment_qr",uri).apply()},
                            onPaymentName={name->paymentName=name;prefs.edit().putString("payment_name",name).apply()},onStatistics={page="Estadísticas"},onSmsPermission={smsPermissionLauncher.launch(Manifest.permission.RECEIVE_SMS)},smsAllowed=smsAllowed)
                    }
                }
            }
        }
    }
}

private fun productsJson(products:List<Product>)=JSONArray().apply{products.forEach{put(JSONObject().put("id",it.id).put("name",it.name).put("price",it.price).put("buyPrice",it.buyPrice).put("stock",it.stock).put("category",it.category))}}
fun salesJson(sales:List<Sale>)=JSONArray().apply{sales.forEach{s->put(JSONObject().put("id",s.id).put("date",s.date).put("total",s.total).put("profit",s.profit).put("payment",s.payment).put("note",s.note).put("status",s.status).put("lines",JSONArray().apply{s.lines.forEach{l->put(JSONObject().put("productId",l.productId).put("name",l.name).put("quantity",l.quantity).put("unitPrice",l.unitPrice).put("unitCost",l.unitCost))}}))}}
private fun loadProducts(raw:String):List<Product> = runCatching {
    val a=JSONArray(raw);(0 until a.length()).map{i->val o=a.getJSONObject(i);Product(o.optString("id",UUID.randomUUID().toString()),o.getString("name"),o.getDouble("price"),o.optDouble("buyPrice",0.0),o.optInt("stock",0),o.optString("category",""))}
}.getOrDefault(emptyList())
fun loadSales(raw:String):List<Sale> = runCatching {
    val a=JSONArray(raw);(0 until a.length()).map{i->val o=a.getJSONObject(i)
        val lines=if(o.has("lines")){val la=o.getJSONArray("lines");(0 until la.length()).map{j->val l=la.getJSONObject(j);SaleLine(l.optString("productId",""),l.getString("name"),l.getInt("quantity"),l.getDouble("unitPrice"),l.optDouble("unitCost",0.0))}}
        else listOf(SaleLine("",o.optString("description","Venta anterior"),1,o.optDouble("amount",0.0),0.0))
        Sale(o.optString("id",UUID.randomUUID().toString()),o.optLong("date",System.currentTimeMillis()),lines,o.optDouble("total",o.optDouble("amount",0.0)),o.optDouble("profit",0.0),o.optString("payment","Anterior"),o.optString("note",""),o.optString("status","Pagada"))
    }
}.getOrDefault(emptyList())
private fun money(v:Double):String=NumberFormat.getCurrencyInstance(Locale("es","CU")).format(v)
private fun dateText(ms:Long)=SimpleDateFormat("dd/MM/yyyy • HH:mm",Locale.getDefault()).format(Date(ms))

@Composable private fun PageHeader(title:String,subtitle:String){Text(title,fontSize=27.sp,fontWeight=FontWeight.Bold,color=Navy);Text(subtitle,color=Muted,fontSize=13.sp)}
@Composable private fun SectionTitle(title:String){Text(title,color=Navy,fontSize=17.sp,fontWeight=FontWeight.Bold)}
@Composable private fun StatCard(title:String,value:String,icon:androidx.compose.ui.graphics.vector.ImageVector,modifier:Modifier=Modifier){
    Card(modifier,colors=CardDefaults.cardColors(containerColor=Color.White),shape=RoundedCornerShape(18.dp)){Column(Modifier.padding(16.dp)){Icon(icon,null,tint=Blue);Spacer(Modifier.height(8.dp));Text(value,fontSize=22.sp,fontWeight=FontWeight.Bold,color=Navy);Text(title,color=Muted,fontSize=12.sp)}}
}
@Composable private fun HomeScreen(products:List<Product>,sales:List<Sale>,modifier:Modifier=Modifier,onProducts:()->Unit,onSales:()->Unit){
    val paid=sales.filter{it.status=="Pagada"||it.status=="Cobrado por SMS"};val revenue=paid.sumOf{it.total};val profit=paid.sumOf{it.profit};val pending=sales.filter{it.status=="Pendiente de transferencia"}
    LazyColumn(modifier.fillMaxSize().padding(horizontal=18.dp),contentPadding=PaddingValues(top=26.dp,bottom=24.dp),verticalArrangement=Arrangement.spacedBy(15.dp)){
        item{Text("BUSINESS MANAGER",color=Blue,fontSize=12.sp,fontWeight=FontWeight.Bold,letterSpacing=1.4.sp);Text("Tu negocio, bajo control.",fontSize=26.sp,fontWeight=FontWeight.Bold,color=Navy);Text("Resumen de tu actividad",color=Muted)}
        item{Card(colors=CardDefaults.cardColors(containerColor=Navy),shape=RoundedCornerShape(22.dp)){Column(Modifier.fillMaxWidth().padding(20.dp)){Text("VENTAS ACUMULADAS",color=Color(0xFFCAD7EC),fontSize=12.sp,fontWeight=FontWeight.Bold);Text(money(revenue),color=Color.White,fontSize=29.sp,fontWeight=FontWeight.Bold);Spacer(Modifier.height(8.dp));Text("${paid.size} ventas cobradas • ${pending.size} pendientes",color=Color(0xFFD5DEED),fontSize=12.sp)}}}
        item{Row(horizontalArrangement=Arrangement.spacedBy(10.dp)){StatCard("Productos",products.size.toString(),Icons.Default.Inventory2,Modifier.weight(1f));StatCard("Ganancia estimada",money(profit),Icons.Default.TrendingUp,Modifier.weight(1f))}}
        item{Row(horizontalArrangement=Arrangement.spacedBy(10.dp)){StatCard("Unidades en stock",products.sumOf{it.stock}.toString(),Icons.Default.Warehouse,Modifier.weight(1f));StatCard("Ventas",sales.size.toString(),Icons.Default.ReceiptLong,Modifier.weight(1f))}}
        item{SectionTitle("Accesos rápidos")}
        item{ActionCard("Inventario","Gestiona productos, precios y existencias",Icons.Default.Inventory2,onProducts)}
        item{ActionCard("Registrar venta","Añade productos al carrito y cobra",Icons.Default.AddShoppingCart,onSales)}
        if(products.any{it.stock<=3})item{Card(colors=CardDefaults.cardColors(containerColor=Color(0xFFFFF7E8)),shape=RoundedCornerShape(15.dp)){Row(Modifier.padding(14.dp),verticalAlignment=Alignment.CenterVertically){Icon(Icons.Default.WarningAmber,null,tint=Color(0xFFB45309));Spacer(Modifier.width(10.dp));Column{Text("Revisa el inventario",color=Navy,fontWeight=FontWeight.SemiBold);Text("${products.count{it.stock<=3}} productos tienen 3 unidades o menos.",color=Muted,fontSize=12.sp)}}}}
        item{Card(colors=CardDefaults.cardColors(containerColor=Color.White),shape=RoundedCornerShape(16.dp)){Row(Modifier.padding(15.dp),verticalAlignment=Alignment.CenterVertically){Icon(Icons.Default.Lock,null,tint=Green);Spacer(Modifier.width(10.dp));Column{Text("Tus datos son locales",fontWeight=FontWeight.SemiBold,color=Navy);Text("Se guardan en este dispositivo, sin cuenta ni servidor.",fontSize=12.sp,color=Muted)}}}}
    }
}
@Composable private fun ActionCard(title:String,sub:String,icon:androidx.compose.ui.graphics.vector.ImageVector,onClick:()->Unit){
    Card(Modifier.fillMaxWidth().clickable{onClick()},colors=CardDefaults.cardColors(containerColor=Color.White),shape=RoundedCornerShape(16.dp)){Row(Modifier.padding(16.dp),verticalAlignment=Alignment.CenterVertically){Box(Modifier.size(44.dp).background(Color(0xFFEAF0FF),RoundedCornerShape(13.dp)),contentAlignment=Alignment.Center){Icon(icon,null,tint=Blue)};Spacer(Modifier.width(12.dp));Column(Modifier.weight(1f)){Text(title,color=Navy,fontWeight=FontWeight.SemiBold);Text(sub,color=Muted,fontSize=12.sp)};Icon(Icons.Default.ChevronRight,null,tint=Muted)}}
}

@Composable private fun ProductsScreen(products:List<Product>,modifier:Modifier=Modifier,onAdd:(Product)->Unit,onUpdate:(Product)->Unit,onDelete:(String)->Unit){
    var editing by remember{mutableStateOf<Product?>(null)};var adding by remember{mutableStateOf(false)};var search by remember{mutableStateOf("")}
    Column(modifier.fillMaxSize().padding(horizontal=18.dp).padding(top=24.dp)){
        PageHeader("Productos","Inventario y control de precios")
        Spacer(Modifier.height(14.dp))
        OutlinedTextField(search,{search=it},modifier=Modifier.fillMaxWidth(),singleLine=true,placeholder={Text("Buscar producto")},leadingIcon={Icon(Icons.Default.Search,null)},shape=RoundedCornerShape(14.dp))
        Spacer(Modifier.height(10.dp))
        Row(verticalAlignment=Alignment.CenterVertically){Text("${products.size} productos",color=Muted,modifier=Modifier.weight(1f));Button(onClick={adding=true}){Icon(Icons.Default.Add,null);Spacer(Modifier.width(5.dp));Text("Añadir")}}
        if(products.isEmpty()) EmptyState("Inventario vacío","Añade productos para comenzar.")
        else LazyColumn(verticalArrangement=Arrangement.spacedBy(9.dp),contentPadding=PaddingValues(bottom=20.dp)){
            items(products.filter{it.name.contains(search,true)||it.category.contains(search,true)},key={it.id}){p->
                Card(colors=CardDefaults.cardColors(containerColor=Color.White),shape=RoundedCornerShape(15.dp)){
                    Column(Modifier.fillMaxWidth().clickable{editing=p}.padding(15.dp)){
                        Row(verticalAlignment=Alignment.CenterVertically){Column(Modifier.weight(1f)){Text(p.name,color=Navy,fontWeight=FontWeight.SemiBold);if(p.category.isNotBlank())Text(p.category,color=Muted,fontSize=11.sp)};Text(money(p.price),color=Blue,fontWeight=FontWeight.Bold)}
                        Spacer(Modifier.height(7.dp));Row(verticalAlignment=Alignment.CenterVertically){Text("Compra: ${money(p.buyPrice)}",color=Muted,fontSize=12.sp);Spacer(Modifier.weight(1f));Text("Stock: ${p.stock}",color=if(p.stock<=3)Color(0xFFB45309) else Muted,fontSize=12.sp)}
                    }
                }
            }
        }
    }
    if(adding||editing!=null){ProductEditor(editing, onDismiss={adding=false;editing=null},onSave={p->if(editing==null)onAdd(p)else onUpdate(p);adding=false;editing=null},onDelete={p->onDelete(p.id);editing=null})}
}
@Composable private fun ProductEditor(existing:Product?,onDismiss:()->Unit,onSave:(Product)->Unit,onDelete:(Product)->Unit){
    var name by remember(existing){mutableStateOf(existing?.name?: "")};var price by remember(existing){mutableStateOf(existing?.price?.toString()?: "")};var buy by remember(existing){mutableStateOf(existing?.buyPrice?.toString()?.takeUnless{it=="0.0"}?: "")};var stock by remember(existing){mutableStateOf(existing?.stock?.toString()?: "0")};var category by remember(existing){mutableStateOf(existing?.category?: "")}
    val p=price.replace(",",".").toDoubleOrNull();val b=buy.replace(",",".").toDoubleOrNull()?:0.0;val s=stock.toIntOrNull()
    AlertDialog(onDismissRequest=onDismiss,title={Text(if(existing==null)"Nuevo producto" else "Editar producto")},text={Column(verticalArrangement=Arrangement.spacedBy(7.dp)){
        OutlinedTextField(name,{name=it},label={Text("Nombre *")},singleLine=true)
        OutlinedTextField(price,{price=it},label={Text("Precio de venta *")},keyboardOptions=KeyboardOptions(keyboardType=KeyboardType.Decimal),singleLine=true)
        OutlinedTextField(buy,{buy=it},label={Text("Precio de compra (opcional)")},keyboardOptions=KeyboardOptions(keyboardType=KeyboardType.Decimal),singleLine=true)
        OutlinedTextField(stock,{stock=it},label={Text("Stock")},keyboardOptions=KeyboardOptions(keyboardType=KeyboardType.Number),singleLine=true)
        OutlinedTextField(category,{category=it},label={Text("Categoría (opcional)")},singleLine=true)
    }},confirmButton={TextButton(onClick={onSave(Product(existing?.id?:UUID.randomUUID().toString(),name.trim(),p!!,b,s!!,category.trim()))},enabled=name.isNotBlank()&&p!=null&&p>=0&&b>=0&&s!=null&&s>=0){Text("Guardar")}},dismissButton={Row{if(existing!=null)TextButton(onClick={onDelete(existing)}){Text("Eliminar")};TextButton(onClick=onDismiss){Text("Cancelar")}}})
}

@Composable private fun SalesScreen(products:List<Product>,sales:List<Sale>,qrUri:String?,paymentName:String,modifier:Modifier=Modifier,onSave:(Sale,List<Product>)->Unit,onMarkPaid:(String)->Unit,onCancelSale:(String)->Unit){
    val context= LocalContext.current
    val qrBitmap=remember(qrUri){runCatching{qrUri?.let{context.contentResolver.openInputStream(Uri.parse(it))?.use{stream->BitmapFactory.decodeStream(stream)?.asImageBitmap()}}}.getOrNull()}
    var cart by remember{mutableStateOf<Map<String,Int>>(emptyMap())};var payment by remember{mutableStateOf("Efectivo")};var note by remember{mutableStateOf("")};var detail by remember{mutableStateOf<Sale?>(null)};var tab by remember{mutableStateOf("Nueva venta")};var historySearch by remember{mutableStateOf("")};var historyFilter by remember{mutableStateOf("Todas")}
    val total=cart.entries.sumOf{(id,q)->(products.find{it.id==id}?.price?:0.0)*q}
    Column(modifier.fillMaxSize().padding(horizontal=18.dp).padding(top=24.dp)){
        PageHeader("Ventas","Carrito, cobros e historial")
        Spacer(Modifier.height(12.dp))
        Row(horizontalArrangement=Arrangement.spacedBy(8.dp)){listOf("Nueva venta","Historial").forEach{t->FilterChip(selected=tab==t,onClick={tab=t},label={Text(t)})}}
        if(tab=="Nueva venta"){
            Row(verticalAlignment=Alignment.CenterVertically){SectionTitle("Añadir al carrito");Spacer(Modifier.weight(1f));Text("${cart.values.sum()} unidades",color=Muted,fontSize=12.sp)}
            if(products.isEmpty())EmptyState("No hay productos","Primero añade productos al inventario.")
            else LazyColumn(Modifier.weight(1f),verticalArrangement=Arrangement.spacedBy(7.dp),contentPadding=PaddingValues(bottom=8.dp)){
                items(products,key={it.id}){p->val q=cart[p.id]?:0
                    Card(colors=CardDefaults.cardColors(containerColor=Color.White),shape=RoundedCornerShape(14.dp)){Row(Modifier.fillMaxWidth().padding(12.dp),verticalAlignment=Alignment.CenterVertically){
                        Column(Modifier.weight(1f)){Text(p.name,color=Navy,fontWeight=FontWeight.SemiBold);Text("${money(p.price)} • Stock: ${p.stock}",color=Muted,fontSize=12.sp)}
                        IconButton(onClick={cart=if(q<=1)cart-p.id else cart+(p.id to q-1)},enabled=q>0){Icon(Icons.Default.RemoveCircleOutline,null)}
                        Text(q.toString(),fontWeight=FontWeight.Bold,color=Navy)
                        IconButton(onClick={if(q<p.stock)cart=cart+(p.id to q+1)}){Icon(Icons.Default.AddCircle,null,tint=Blue)}
                    }}
                }
            }
            Card(colors=CardDefaults.cardColors(containerColor=Color.White),shape=RoundedCornerShape(16.dp)){
                Column(Modifier.padding(14.dp),verticalArrangement=Arrangement.spacedBy(8.dp)){
                    Text("Forma de pago",color=Navy,fontWeight=FontWeight.SemiBold)
                    Row(horizontalArrangement=Arrangement.spacedBy(6.dp)){listOf("Efectivo","Transferencia","Otro").forEach{FilterChip(selected=payment==it,onClick={payment=it},label={Text(it)})}}
                    if(payment=="Transferencia"){if(paymentName.isNotBlank())Text("Enviar a: $paymentName",color=Navy,fontWeight=FontWeight.SemiBold,fontSize=13.sp);if(qrBitmap!=null)Image(qrBitmap,null,Modifier.fillMaxWidth().heightIn(max=170.dp),alignment=Alignment.Center) else Text("No hay un QR configurado. Puedes añadirlo en Más → Datos de cobro.",color=Color(0xFFB45309),fontSize=12.sp);Text("Total a transferir: ${money(total)}. La venta quedará pendiente hasta que llegue el SMS de confirmación.",color=Muted,fontSize=12.sp)}
                    OutlinedTextField(note,{note=it},modifier=Modifier.fillMaxWidth(),label={Text("Nota (opcional)")},singleLine=true)
                    Row(verticalAlignment=Alignment.CenterVertically){Column(Modifier.weight(1f)){Text("Total",color=Muted);Text(money(total),fontSize=23.sp,fontWeight=FontWeight.Bold,color=Navy)};Button(onClick={
                        val lines=cart.mapNotNull{(id,q)->products.find{it.id==id}?.let{SaleLine(it.id,it.name,q,it.price,it.buyPrice)}}
                        val profit=lines.sumOf{(it.unitPrice-it.unitCost)*it.quantity}
                        val sale=Sale(UUID.randomUUID().toString(),System.currentTimeMillis(),lines,total,profit,payment,note.trim(),if(payment=="Transferencia")"Pendiente de transferencia" else "Pagada")
                        val updated=products.map{p->val qty=cart[p.id]?:0;if(qty>0)p.copy(stock=p.stock-qty)else p}
                        onSave(sale,updated);cart=emptyMap();note="";tab="Historial"
                    },enabled=cart.isNotEmpty()&&cart.all{(id,q)->q>0&&(products.find{it.id==id}?.stock?:0)>=q}){Text("Registrar venta")}}
                }
            }
        }else{
            if(sales.isEmpty())EmptyState("Sin ventas todavía","Las ventas registradas aparecerán aquí.")
            else Column(Modifier.weight(1f)){
                OutlinedTextField(historySearch,{historySearch=it},modifier=Modifier.fillMaxWidth(),singleLine=true,placeholder={Text("Buscar por producto o nota")},leadingIcon={Icon(Icons.Default.Search,null)})
                Row(horizontalArrangement=Arrangement.spacedBy(5.dp),modifier=Modifier.padding(vertical=8.dp)){listOf("Todas","Pagadas","Pendientes").forEach{f->FilterChip(selected=historyFilter==f,onClick={historyFilter=f},label={Text(f)})}}
                val visibleSales=sales.filter{s->(historyFilter=="Todas"||(historyFilter=="Pagadas"&&(s.status=="Pagada"||s.status=="Cobrado por SMS"))||(historyFilter=="Pendientes"&&s.status=="Pendiente de transferencia"))&&(historySearch.isBlank()||s.lines.any{it.name.contains(historySearch,true)}||s.note.contains(historySearch,true))}.reversed()
                if(visibleSales.isEmpty())EmptyState("No hay resultados","Prueba otro filtro o búsqueda.") else LazyColumn(Modifier.weight(1f),verticalArrangement=Arrangement.spacedBy(8.dp),contentPadding=PaddingValues(bottom=20.dp)){
                items(visibleSales,key={it.id}){s->Card(Modifier.fillMaxWidth().clickable{detail=s},colors=CardDefaults.cardColors(containerColor=Color.White),shape=RoundedCornerShape(14.dp)){
                    Row(Modifier.padding(15.dp),verticalAlignment=Alignment.CenterVertically){Column(Modifier.weight(1f)){Text(dateText(s.date),color=Muted,fontSize=11.sp);Text(s.lines.joinToString{ "${it.quantity} × ${it.name}" },color=Navy,fontWeight=FontWeight.Medium);Text("${s.payment} • ${s.status}",color=if(s.status=="Pagada"||s.status=="Cobrado por SMS")Green else Color(0xFFB45309),fontSize=11.sp)};Text(money(s.total),color=Green,fontWeight=FontWeight.Bold)}
                }}
                }
            }
        }
    }
    detail?.let{s->AlertDialog(onDismissRequest={detail=null},title={Text("Detalle de venta")},text={Column(verticalArrangement=Arrangement.spacedBy(8.dp)){
        Text(dateText(s.date),color=Muted,fontSize=12.sp)
        s.lines.forEach{l->Row{Text("${l.quantity} × ${l.name}",Modifier.weight(1f),color=Navy);Text(money(l.unitPrice*l.quantity),color=Navy)}}
        Divider();Row{Text("Total",Modifier.weight(1f),fontWeight=FontWeight.Bold);Text(money(s.total),fontWeight=FontWeight.Bold)}
        Text("Ganancia estimada: ${money(s.profit)}",color=Green);Text("Pago: ${s.payment} • ${s.status}",color=Muted);if(s.note.isNotBlank())Text("Nota: ${s.note}")
    }},confirmButton={Row{if(s.status=="Pendiente de transferencia"){TextButton(onClick={onMarkPaid(s.id);detail=null}){Text("Marcar pagada")};TextButton(onClick={onCancelSale(s.id);detail=null},colors=ButtonDefaults.textButtonColors(contentColor=Color(0xFFB42318))){Text("Cancelar venta")}};TextButton(onClick={detail=null}){Text("Cerrar")}}})}
}

@Composable private fun StatisticsScreen(products:List<Product>,sales:List<Sale>,modifier:Modifier=Modifier){
    val now=System.currentTimeMillis()
    val todayStart=remember(now){java.util.Calendar.getInstance().apply{timeInMillis=now;set(java.util.Calendar.HOUR_OF_DAY,0);set(java.util.Calendar.MINUTE,0);set(java.util.Calendar.SECOND,0);set(java.util.Calendar.MILLISECOND,0)}.timeInMillis}
    val monthStart=remember(now){java.util.Calendar.getInstance().apply{timeInMillis=now;set(java.util.Calendar.DAY_OF_MONTH,1);set(java.util.Calendar.HOUR_OF_DAY,0);set(java.util.Calendar.MINUTE,0);set(java.util.Calendar.SECOND,0);set(java.util.Calendar.MILLISECOND,0)}.timeInMillis}
    val paid=sales.filter{it.status=="Pagada"||it.status=="Cobrado por SMS"}
    val pending=sales.filter{it.status=="Pendiente de transferencia"}
    val today=paid.filter{it.date>=todayStart}
    val month=paid.filter{it.date>=monthStart}
    val best=paid.flatMap{it.lines}.groupBy{it.name}.mapValues{entry->entry.value.sumOf{it.quantity}}.entries.sortedByDescending{it.value}.take(5)
    LazyColumn(modifier.fillMaxSize().padding(horizontal=18.dp),contentPadding=PaddingValues(top=24.dp,bottom=28.dp),verticalArrangement=Arrangement.spacedBy(12.dp)){
        item{PageHeader("Estadísticas","Resumen del rendimiento de tu negocio")}
        item{Row(horizontalArrangement=Arrangement.spacedBy(10.dp)){StatCard("Ingresos cobrados",money(paid.sumOf{it.total}),Icons.Default.AccountBalance,Modifier.weight(1f));StatCard("Ganancia estimada",money(paid.sumOf{it.profit}),Icons.Default.TrendingUp,Modifier.weight(1f))}}
        item{Row(horizontalArrangement=Arrangement.spacedBy(10.dp)){StatCard("Hoy",money(today.sumOf{it.total}),Icons.Default.Today,Modifier.weight(1f));StatCard("Este mes",money(month.sumOf{it.total}),Icons.Default.CalendarMonth,Modifier.weight(1f))}}
        item{Card(colors=CardDefaults.cardColors(containerColor=Color.White),shape=RoundedCornerShape(16.dp)){Column(Modifier.fillMaxWidth().padding(15.dp),verticalArrangement=Arrangement.spacedBy(7.dp)){
            Text("Estado de las ventas",color=Navy,fontWeight=FontWeight.SemiBold)
            Row(verticalAlignment=Alignment.CenterVertically){Text("Ventas cobradas",Modifier.weight(1f),color=Muted);Text(paid.size.toString(),color=Green,fontWeight=FontWeight.Bold)}
            Row(verticalAlignment=Alignment.CenterVertically){Text("Transferencias pendientes",Modifier.weight(1f),color=Muted);Text(pending.size.toString(),color=Color(0xFFB45309),fontWeight=FontWeight.Bold)}
            Row(verticalAlignment=Alignment.CenterVertically){Text("Importe pendiente",Modifier.weight(1f),color=Muted);Text(money(pending.sumOf{it.total}),color=Color(0xFFB45309),fontWeight=FontWeight.Bold)}
            Row(verticalAlignment=Alignment.CenterVertically){Text("Ventas registradas",Modifier.weight(1f),color=Muted);Text(sales.size.toString(),color=Navy,fontWeight=FontWeight.Bold)}
        }}}
        item{Card(colors=CardDefaults.cardColors(containerColor=Color.White),shape=RoundedCornerShape(16.dp)){Column(Modifier.fillMaxWidth().padding(15.dp),verticalArrangement=Arrangement.spacedBy(8.dp)){
            Text("Productos más vendidos",color=Navy,fontWeight=FontWeight.SemiBold)
            if(best.isEmpty())Text("Todavía no hay ventas cobradas.",color=Muted,fontSize=12.sp)
            else best.forEachIndexed{index,entry->Row(verticalAlignment=Alignment.CenterVertically){Text("${index+1}. ${entry.key}",Modifier.weight(1f),color=Navy);Text("${entry.value} uds.",color=Blue,fontWeight=FontWeight.SemiBold)}}
        }}}
        item{Card(colors=CardDefaults.cardColors(containerColor=Color.White),shape=RoundedCornerShape(16.dp)){Column(Modifier.fillMaxWidth().padding(15.dp),verticalArrangement=Arrangement.spacedBy(7.dp)){
            Text("Inventario",color=Navy,fontWeight=FontWeight.SemiBold)
            Row{Text("Productos registrados",Modifier.weight(1f),color=Muted);Text(products.size.toString(),color=Navy,fontWeight=FontWeight.Bold)}
            Row{Text("Unidades disponibles",Modifier.weight(1f),color=Muted);Text(products.sumOf{it.stock}.toString(),color=Navy,fontWeight=FontWeight.Bold)}
            Row{Text("Productos con poco stock (3 o menos)",Modifier.weight(1f),color=Muted);Text(products.count{it.stock<=3}.toString(),color=if(products.any{it.stock<=3})Color(0xFFB45309) else Green,fontWeight=FontWeight.Bold)}
        }}}
        item{Text("Las ganancias son estimadas y dependen de que hayas introducido el precio de compra de cada producto.",color=Muted,fontSize=11.sp)}
    }
}

@Composable private fun MoreScreen(products:List<Product>,sales:List<Sale>,qrUri:String?,paymentName:String,modifier:Modifier=Modifier,onStatistics:()->Unit,onRestore:(List<Product>,List<Sale>)->Unit,onQr:(String?)->Unit,onPaymentName:(String)->Unit,onSmsPermission:()->Unit,smsAllowed:Boolean){
    val context= LocalContext.current;var message by remember{mutableStateOf<String?>(null)}
    val createBackup=rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/json")){uri->
        if(uri!=null)runCatching{val root=JSONObject().put("format","business_manager_backup").put("version",2).put("products",productsJson(products)).put("sales",salesJson(sales));context.contentResolver.openOutputStream(uri)?.use{it.write(root.toString(2).toByteArray())}?:error("No se pudo guardar")}.onSuccess{message="Copia creada correctamente."}.onFailure{message="Error: ${it.message}"}}
    val restoreBackup=rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()){uri->
        if(uri!=null)runCatching{val raw=context.contentResolver.openInputStream(uri)?.bufferedReader()?.use{it.readText()}?:error("No se pudo leer");val root=JSONObject(raw);require(root.optString("format")=="business_manager_backup");Pair(loadProducts(root.getJSONArray("products").toString()),loadSales(root.getJSONArray("sales").toString()))}.onSuccess{onRestore(it.first,it.second);message="Copia restaurada. Los datos actuales fueron reemplazados."}.onFailure{message="No se pudo restaurar: ${it.message}"}}
    val qrPicker=rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()){uri->if(uri!=null){runCatching{context.contentResolver.takePersistableUriPermission(uri,android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION)};onQr(uri.toString())}}
    val bitmap=remember(qrUri){runCatching{qrUri?.let{context.contentResolver.openInputStream(Uri.parse(it))?.use{stream->BitmapFactory.decodeStream(stream)?.asImageBitmap()}}}.getOrNull()}
    LazyColumn(modifier.fillMaxSize().padding(horizontal=18.dp),contentPadding=PaddingValues(top=24.dp,bottom=28.dp),verticalArrangement=Arrangement.spacedBy(12.dp)){
        item{PageHeader("Más","Herramientas y configuración")}
        item{SectionTitle("Cobros y transferencias")}
        item{Card(colors=CardDefaults.cardColors(containerColor=Color.White),shape=RoundedCornerShape(16.dp)){Column(Modifier.fillMaxWidth().padding(15.dp),verticalArrangement=Arrangement.spacedBy(9.dp)){
            Text("Datos de cobro",color=Navy,fontWeight=FontWeight.SemiBold)
            OutlinedTextField(paymentName,onPaymentName,modifier=Modifier.fillMaxWidth(),label={Text("Titular o referencia de pago")},singleLine=true)
            if(bitmap!=null)Image(bitmap,null,Modifier.fillMaxWidth().heightIn(max=220.dp),alignment=Alignment.Center)
            else Text("No has añadido un QR todavía.",color=Muted,fontSize=12.sp)
            Row(horizontalArrangement=Arrangement.spacedBy(8.dp)){OutlinedButton(onClick={qrPicker.launch(arrayOf("image/*"))},modifier=Modifier.weight(1f)){Icon(Icons.Default.QrCode,null);Spacer(Modifier.width(5.dp));Text("Añadir QR")};if(qrUri!=null)TextButton(onClick={onQr(null)}){Text("Quitar")}}
            Text("El QR se guarda solo en este teléfono. Las ventas por transferencia quedan pendientes hasta confirmar el cobro.",color=Muted,fontSize=11.sp)
        }}}
        item{Card(colors=CardDefaults.cardColors(containerColor=Color.White),shape=RoundedCornerShape(16.dp)){Column(Modifier.padding(15.dp),verticalArrangement=Arrangement.spacedBy(8.dp)){Text("Confirmación automática por SMS",color=Navy,fontWeight=FontWeight.SemiBold);Text(if(smsAllowed)"Permiso concedido. Los SMS nuevos de PAGOxMOVIL podrán conciliarse localmente." else "Permite recibir y analizar SMS nuevos para buscar pagos coincidentes. Los mensajes no se envían a ningún servidor.",color=Muted,fontSize=12.sp);Button(onClick=onSmsPermission,enabled=!smsAllowed){Text(if(smsAllowed)"Permiso concedido" else "Permitir lectura de SMS")}}}}
        item{SectionTitle("Gestión")}
        item{InfoCard(Icons.Default.People,"Clientes","Módulo pendiente de desarrollo")}
        item{InfoCard(Icons.Default.LocalShipping,"Proveedores","Módulo pendiente de desarrollo")}
        item{InfoCard(Icons.Default.ReceiptLong,"Gastos","Módulo pendiente de desarrollo")}
        item{InfoCard(Icons.Default.Handyman,"Servicios y encargos","Módulo pendiente de desarrollo")}
        item{Card(Modifier.fillMaxWidth().clickable{onStatistics()},colors=CardDefaults.cardColors(containerColor=Color.White),shape=RoundedCornerShape(15.dp)){Row(Modifier.padding(15.dp),verticalAlignment=Alignment.CenterVertically){Icon(Icons.Default.QueryStats,null,tint=Blue);Spacer(Modifier.width(12.dp));Column(Modifier.weight(1f)){Text("Estadísticas",color=Navy,fontWeight=FontWeight.SemiBold);Text("Ingresos, ganancias, pagos pendientes y productos más vendidos",color=Muted,fontSize=12.sp)};Icon(Icons.Default.ChevronRight,null,tint=Muted)}}}
        item{SectionTitle("Tus datos")}
        item{Card(colors=CardDefaults.cardColors(containerColor=Color.White),shape=RoundedCornerShape(16.dp)){Column(Modifier.padding(15.dp),verticalArrangement=Arrangement.spacedBy(10.dp)){
            Row(verticalAlignment=Alignment.CenterVertically){Icon(Icons.Default.Backup,null,tint=Blue);Spacer(Modifier.width(10.dp));Column{Text("Copias de seguridad",fontWeight=FontWeight.SemiBold,color=Navy);Text("Exporta o restaura productos e historial",fontSize=12.sp,color=Muted)}}
            Row(horizontalArrangement=Arrangement.spacedBy(8.dp)){OutlinedButton(onClick={createBackup.launch("BusinessManager_${SimpleDateFormat("yyyyMMdd_HHmm",Locale.US).format(Date())}.json")},modifier=Modifier.weight(1f)){Text("Crear copia")};Button(onClick={restoreBackup.launch(arrayOf("application/json","text/*"))},modifier=Modifier.weight(1f)){Text("Restaurar")}}
            Text("La restauración reemplaza los productos y las ventas. El QR y otros datos privados no se incluyen.",fontSize=11.sp,color=Muted)
        }}}
        item{InfoCard(Icons.Default.Lock,"Privacidad local","Sin cuenta ni servidor. Tus datos permanecen en este dispositivo.")}
    }
    message?.let{AlertDialog(onDismissRequest={message=null},title={Text("Business Manager")},text={Text(it)},confirmButton={TextButton(onClick={message=null}){Text("Aceptar")}})}
}
@Composable private fun InfoCard(icon:androidx.compose.ui.graphics.vector.ImageVector,title:String,subtitle:String){Card(colors=CardDefaults.cardColors(containerColor=Color.White),shape=RoundedCornerShape(15.dp)){Row(Modifier.fillMaxWidth().padding(15.dp),verticalAlignment=Alignment.CenterVertically){Icon(icon,null,tint=Blue);Spacer(Modifier.width(12.dp));Column{Text(title,color=Navy,fontWeight=FontWeight.SemiBold);Text(subtitle,color=Muted,fontSize=12.sp)}}}}
@Composable private fun EmptyState(title:String,message:String){Column(Modifier.fillMaxWidth().padding(vertical=34.dp),horizontalAlignment=Alignment.CenterHorizontally){Icon(Icons.Default.Inbox,null,tint=Color.LightGray,modifier=Modifier.size(40.dp));Spacer(Modifier.height(10.dp));Text(title,color=Navy,fontWeight=FontWeight.SemiBold);Text(message,color=Muted,fontSize=12.sp)}}
