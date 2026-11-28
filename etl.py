"""Construye los datamarts reproducibles desde la exportación oficial OLTP."""
import argparse
import csv
import json
import sqlite3
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent
MONEY = Decimal("0.000001")
SCHEMA = {
    "Fecha": "FechaId int, Fecha date, Anio int, Trimestre string, Mes string, PeriodoMes string, PeriodoTrimestre string",
    "Producto": "ProductoId int, Producto string, SKU string, Categoria string, Subcategoria string",
    "Sucursal": "SucursalId int, Sucursal string",
    "Geografia": "GeografiaId int, Pais string, Estado string, Ciudad string, CiudadCompleta string",
    "Promocion": "PromocionId int, Promocion string, Tipo string, CategoriaOferta string",
    "Cliente": "ClienteId int, PersonaId int, TiendaId int",
}
FACT = "PedidoId int, LineaId int, FechaId int, ProductoId int, SucursalId int, GeografiaId int, PromocionId int, ClienteId int, Canal string, Unidades int, PrecioUnitario money, TasaDescuento decimal, VentaBruta money, Descuento money, VentaNeta money"
MARTS = {"InternetSales": "Internet", "ResellerSales": "Revendedores"}
SCHEMA.update({mart: FACT for mart in MARTS})
DIM_KEYS = {table: cols.split()[0] for table, cols in SCHEMA.items() if table not in MARTS}
MONTHS = "Enero Febrero Marzo Abril Mayo Junio Julio Agosto Septiembre Octubre Noviembre Diciembre".split()


def fields(table):
    return [tuple(col.split()) for col in SCHEMA[table].split(", ")]


def read_rows(source, table):
    with source.open(table + ".csv") as stream:
        raw = stream.read()
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            data = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if table == "Store":
        return [row.strip("\r\n").split("+|") for row in data.split("&|") if row.strip()]
    return [row.split("\t") for row in data.splitlines() if row]


def key_date(day):
    return int(day.strftime("%Y%m%d"))


def transform(source):
    def idx(table):
        return {int(row[0]): row for row in read_rows(source, table)}

    headers = idx("SalesOrderHeader")
    customers = idx("Customer")
    states = idx("StateProvince")
    countries = {row[0]: row[1] for row in read_rows(source, "CountryRegion")}
    products = idx("Product")
    subcats = idx("ProductSubcategory")
    cats = idx("ProductCategory")
    stores = idx("Store")
    offers = idx("SpecialOffer")
    offer_pairs = {(int(row[0]), int(row[1])) for row in read_rows(source, "SpecialOfferProduct")}

    date_min = min(date.fromisoformat(row[2][:10]) for row in headers.values())
    date_max = max(date.fromisoformat(row[2][:10]) for row in headers.values())
    data = {table: [] for table in SCHEMA}
    start = date(date_min.year, 1, 1)
    end = date(date_max.year, 12, 31)
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        quarter = (day.month - 1) // 3 + 1
        data["Fecha"].append((key_date(day), day.isoformat(), day.year, f"T{quarter}",
                             MONTHS[day.month - 1], f"{day:%Y-%m}", f"{day.year} T{quarter}"))

    for pid, product in products.items():
        sub = subcats.get(int(product[18] or 0))
        cat = cats.get(int(sub[1])) if sub else None
        data["Producto"].append((pid, product[1], product[2], cat[1] if cat else "Sin categoría",
                                 sub[2] if sub else "Sin subcategoría"))
    data["Sucursal"] = [(0, "Sin sucursal · Internet")] + [(sid, row[1]) for sid, row in stores.items()]
    data["Promocion"] = [(oid, "Sin descuento" if oid == 1 else row[1], row[3], row[4])
                         for oid, row in offers.items()]
    data["Cliente"] = [(cid, int(row[1]) if row[1] else None, int(row[2]) if row[2] else None)
                       for cid, row in customers.items()]

    geo_by_address = {}
    geo_ids = {}
    ship_addresses = {int(row[14]) for row in headers.values()}
    for aid, address in sorted(idx("Address").items()):
        if aid not in ship_addresses:
            continue
        state = states[int(address[4])]
        geo = (countries[state[2]], state[4], address[3])
        if geo not in geo_ids:
            geo_ids[geo] = len(geo_ids) + 1
            data["Geografia"].append((geo_ids[geo], *geo, " · ".join(reversed(geo))))
        geo_by_address[aid] = geo_ids[geo]

    seen = set()
    totals = Counter()
    differences = 0
    for row in read_rows(source, "SalesOrderDetail"):
        order, line, qty, pid, offer = map(int, (row[0], row[1], row[3], row[4], row[5]))
        if (order, line) in seen or (offer, pid) not in offer_pairs or qty <= 0:
            raise ValueError(f"Línea inválida {order}/{line}")
        seen.add((order, line))
        header = headers[order]
        if header[6] not in {"0", "1"}:
            raise ValueError(f"Canal inválido en pedido {order}")
        online = header[6] == "1"
        cid = int(header[10])
        store = 0 if online else int(customers[cid][2] or 0)
        if not online and store not in stores:
            raise ValueError(f"Revendedor sin tienda en pedido {order}")
        unit, rate = Decimal(row[6]), Decimal(row[7])
        if unit < 0 or not 0 <= rate <= 1:
            raise ValueError(f"Precio o descuento inválido {order}/{line}")
        gross = (unit * qty).quantize(MONEY)
        net = (gross * (1 - rate)).quantize(MONEY)
        if abs(net - Decimal(row[8])) > MONEY:
            raise ValueError(f"Importe de línea no conciliado {order}/{line}")
        differences += net != Decimal(row[8])
        totals[order] += net
        mart = "InternetSales" if online else "ResellerSales"
        data[mart].append((order, line, key_date(date.fromisoformat(header[2][:10])), pid, store,
                           geo_by_address[int(header[14])], offer, cid, MARTS[mart], qty, unit, rate,
                           gross, gross - net, net))

    if totals.keys() != headers.keys():
        raise ValueError("Hay pedidos sin detalle en la fuente")
    deltas = [abs(total - Decimal(headers[order][19])) for order, total in totals.items()]
    max_delta = max(deltas)
    if max_delta > Decimal("0.0001"):
        raise ValueError(f"Descuadre de subtotales: {max_delta}")
    audit = {
        "primera_venta": str(date_min), "ultima_venta": str(date_max),
        "lineas_con_diferencia_de_hasta_0_000001": differences,
        "max_diferencia_subtotal_pedido": str(max_delta),
        "datamarts": {mart: {"lineas": len(data[mart]), "pedidos": len({r[0] for r in data[mart]}),
                             "unidades": sum(r[9] for r in data[mart]),
                             "venta_neta": str(sum(r[-1] for r in data[mart]))} for mart in MARTS},
    }
    return data, audit


def write_datamarts(target, data, audit):
    target.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as staging:
        stage = Path(staging)
        with sqlite3.connect(stage / "Ventas.sqlite") as db:
            db.execute("PRAGMA foreign_keys = ON")
            for table, rows in data.items():
                cols = fields(table)
                definitions = [f"{name} " + ("INTEGER" if kind == "int" else "TEXT")
                               for name, kind in cols]
                if table in MARTS:
                    definitions.append("PRIMARY KEY (PedidoId, LineaId)")
                    definitions.extend(f"FOREIGN KEY ({key}) REFERENCES {dim} ({key})"
                                       for dim, key in DIM_KEYS.items())
                else:
                    definitions.append(f"PRIMARY KEY ({cols[0][0]})")
                db.execute(f"CREATE TABLE {table} ({', '.join(definitions)})")
                placeholders = ", ".join("?" for _ in cols)
                db.executemany(f"INSERT INTO {table} VALUES ({placeholders})",
                               (tuple(str(v) if isinstance(v, Decimal) else v for v in row) for row in rows))
                with (stage / f"{table}.csv").open("w", encoding="utf-8", newline="") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(name for name, _ in cols)
                    writer.writerows(rows)
        db.close()
        (stage / "control-etl.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
        for file in stage.iterdir():
            file.replace(target / file.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fuente", type=Path, default=ROOT / "fuente" / "AdventureWorks-oltp-install-script.zip")
    parser.add_argument("--destino", type=Path, default=ROOT / "datos")
    args = parser.parse_args()
    with ZipFile(args.fuente) as source:
        data, audit = transform(source)
    write_datamarts(args.destino, data, audit)
    print(json.dumps(audit, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

