# AdventureWorks · Inteligencia comercial

Proyecto de VS Code y Power BI Desktop para los módulos **ETL y visualización** del proyecto de Introducción a Ciencia de Datos. El flujo construye los datamarts Internet Sales y Reseller Sales desde AdventureWorks operacional y permite compararlos en un informe interactivo de cuatro páginas.

## Abrir el proyecto

1. Abre `AdventureWorks.code-workspace` en VS Code. El ETL usa Python 3 y la biblioteca estándar.
2. Abre `AdventureWorks.pbip` en Power BI Desktop. Si acabas de clonar el proyecto o lo guardaste en otra carpeta, ejecuta primero `python crear_powerbi.py` desde la raíz para configurar la ruta local de los datos. En Power BI, usa **Inicio → Actualizar** para cargar los CSV y reconstruir la caché.
3. Para volver a generar los datos, ejecuta **Ctrl+Shift+B** en VS Code o `python etl.py`. Después actualiza el informe en Power BI. Si mueves la carpeta, cambia **CarpetaDatos** en **Transformar datos → Editar parámetros** y actualiza. También puedes ejecutar `python crear_powerbi.py` antes de abrir el informe para regenerar las definiciones con la ruta nueva. La regeneración escribe de nuevo las definiciones que administra el script.

## Fuente y carga

- `fuente/AdventureWorks-oltp-install-script.zip` es la exportación oficial usada por el ETL. Contiene los registros operacionales y el script de instalación. El ETL lee las tablas directamente del ZIP, por lo que también funciona sin una instancia SQL Server.
- `fuente/AdventureWorks2022.bak` y `fuente/AdventureWorksDW2022.bak` son los respaldos de Microsoft para SQL Server 2022. Se pueden restaurar en SQL Server usando SSMS. El ZIP que alimenta el tablero es una publicación independiente de esos respaldos. La bodega original DW queda disponible para comparación y los datamarts se reconstruyen desde OLTP.
- Los respaldos `.bak` se distribuyen con Git LFS. Para descargarlos después de clonar, ejecuta `git lfs install` y `git lfs pull` en la raíz del repositorio.
- `datos/Ventas.sqlite` contiene las dimensiones y los dos hechos en tablas físicas con claves primarias y foráneas. Power BI consume los CSV del mismo proceso, anexando los dos hechos en la tabla `Ventas` para compartir segmentadores.
- `datos/control-etl.json` registra el rango de fechas, conteos, sumas y el máximo desfase de redondeo contra los subtotales de los pedidos.

[Descargas y guía oficial de restauración de AdventureWorks](https://learn.microsoft.com/en-us/sql/samples/adventureworks-install-configure?view=sql-server-ver16&tabs=ssms)

## Cargar la bodega en PostgreSQL y verla en pgAdmin

1. En pgAdmin, conéctate a tu servidor PostgreSQL y crea una base vacía llamada `adventureworks_ventas`. Usa un usuario con permisos para crear esquemas en esa base.
2. Abre `postgres.ini` en VS Code. El archivo ya está configurado para `localhost:5432`, usuario `postgres` y base `adventureworks_ventas`. Cambia esos valores si tu conexión en pgAdmin usa otros. Si omites un valor, se puede tomar de la variable de entorno `PG*` correspondiente.
3. En VS Code, presiona **Ctrl+Shift+B** o ejecuta `python etl.py` desde la raíz del proyecto. El ETL busca `psql` en el PATH y en la carpeta estándar de PostgreSQL en Windows. Si lo instalaste en otra ubicación, puedes indicar la ruta con `--psql`.

   Si tu servidor requiere contraseña, puedes guardarla en el [archivo de contraseñas de PostgreSQL](https://www.postgresql.org/docs/18/libpq-pgpass.html), ubicado en `%APPDATA%\postgresql\pgpass.conf` en Windows.
4. En pgAdmin, actualiza el árbol de la base y abre **Schemas → bodega_ventas → Tables**. En **Query Tool**, puedes comprobar ambos canales con esta consulta.

   ```sql
   SELECT 'Internet' AS canal, COUNT(*) AS lineas, SUM(ventaneta) AS venta_neta
   FROM bodega_ventas.internetsales
   UNION ALL
   SELECT 'Revendedores', COUNT(*), SUM(ventaneta)
   FROM bodega_ventas.resellersales;
   ```

Cada carga reemplaza los datos de las ocho tablas de `bodega_ventas` en una sola transacción. Si falla, PostgreSQL conserva la versión anterior. El ETL también genera SQLite, los CSV de Power BI y el archivo de control. Puedes ejecutar `python etl.py --no-postgres` para generar solo esos archivos.

## Modelo dimensional

```mermaid
erDiagram
    FECHA ||--o{ INTERNET_SALES : fecha
    PRODUCTO ||--o{ INTERNET_SALES : producto
    SUCURSAL ||--o{ INTERNET_SALES : sucursal
    GEOGRAFIA ||--o{ INTERNET_SALES : destino
    PROMOCION ||--o{ INTERNET_SALES : oferta
    CLIENTE ||--o{ INTERNET_SALES : comprador
    FECHA ||--o{ RESELLER_SALES : fecha
    PRODUCTO ||--o{ RESELLER_SALES : producto
    SUCURSAL ||--o{ RESELLER_SALES : sucursal
    GEOGRAFIA ||--o{ RESELLER_SALES : destino
    PROMOCION ||--o{ RESELLER_SALES : oferta
    CLIENTE ||--o{ RESELLER_SALES : comprador
```

Cada fila de hecho representa **una línea de pedido** identificada por `PedidoId` y `LineaId`. `SalesOrderHeader.OnlineOrderFlag` identifica el canal. Las dos tablas registran unidades, precio unitario, tasa de descuento de línea, venta bruta, monto descontado y venta neta.

| Dimensión | Origen y uso |
| --- | --- |
| Fecha | Calendario generado a partir de `SalesOrderHeader.OrderDate`, con año, trimestre y mes. |
| Producto | `Product`, `ProductSubcategory` y `ProductCategory`. Identifica el SKU y su clasificación. |
| Sucursal | `Customer.StoreID → Store`. Identifica la tienda revendedora. El canal Internet usa el miembro «Sin sucursal · Internet». |
| Geografía | `SalesOrderHeader.ShipToAddressID → Address → StateProvince → CountryRegion`. Ciudad, estado y país del envío. |
| Promoción | `SpecialOffer`. El ETL verifica la combinación oferta-producto mediante `SpecialOfferProduct`. |
| Cliente | `Customer`. Conserva los identificadores de cliente, persona y tienda correspondientes. |

**Indicadores.** Venta bruta = unidades × precio unitario. Venta neta = venta bruta × (1 − tasa de descuento). Descuento = venta bruta − venta neta. El importe de ventas es el subtotal de mercancía tras descuento, antes de impuestos y flete, presentado en USD según el supuesto de moneda base del proyecto. Pedidos se cuenta por identificador distinto. Ticket promedio = venta neta ÷ pedidos. Porcentaje de descuento = descuento ÷ venta bruta.

## Informe

| Página | Análisis |
| --- | --- |
| Resumen | Ventas, pedidos, unidades y ticket medio. Tendencia mensual, países, categorías y canales. |
| Tiempo | Ventas por año, trimestre y mes. Selección de un periodo y comparación de canales. |
| Sucursales y geografía | Ventas de revendedores por tienda y distribución total por país y ciudad de envío. |
| Productos y promociones | Ventas por producto, ventas asociadas a cada promoción y monto de descuento. |

Las métricas se recalculan con los filtros de cada página. Para revisar un datamart, selecciona **Internet** o **Revendedores** en el filtro **Canal**.

## Resultado verificado

El conjunto de datos abarca desde el 30 de mayo de 2022 hasta el 29 de junio de 2025. Las primeras y últimas agrupaciones del informe pueden cubrir periodos parciales.

| Canal | Líneas | Pedidos | Unidades | Ventas netas (USD) |
| --- | ---: | ---: | ---: | ---: |
| Internet | 60.398 | 27.659 | 60.398 | 29.358.677,22 |
| Revendedores | 60.919 | 3.806 | 214.516 | 80.487.704,18 |
| **Total** | **121.317** | **31.465** | **274.914** | **109.846.381,40** |

Las cifras se comprobaron con una consulta DAX sobre el modelo cargado en Power BI Desktop. SQLite pasó las comprobaciones de integridad y de claves foráneas.
