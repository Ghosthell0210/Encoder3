# Business Manager

Aplicación Android nativa para organizar pequeños negocios, tiendas, reventa y servicios.

## Estado actual
Primera base funcional:
- Panel de inicio con resumen.
- Registro local de productos, precios y existencias.
- Registro local de ventas.
- Persistencia en el almacenamiento privado de la aplicación.
- Interfaz en español y funcionamiento sin cuenta ni servidor.

Los módulos de clientes/deudas, proveedores, gastos, servicios, estadísticas y copias de seguridad están previstos para siguientes versiones.

## Compilar
El workflow de GitHub Actions compila una APK de depuración en cada push a `main` y también puede ejecutarse manualmente.

Artefacto: `BusinessManager-debug-apk`.

## Tecnologías
- Kotlin
- Jetpack Compose
- Material 3
- Android Gradle Plugin 8.7.3
