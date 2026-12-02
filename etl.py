"""Construye los datamarts reproducibles desde la exportación oficial OLTP."""
import argparse
import csv
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from collections import Counter
from configparser import ConfigParser
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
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


def constraints(table, prefix=""):
    if table not in MARTS:
        return [f"PRIMARY KEY ({DIM_KEYS[table]})"]
    return ["PRIMARY KEY (PedidoId, LineaId)"] + [
        f"FOREIGN KEY ({key}) REFERENCES {prefix}{dim} ({key})"
        for dim, key in DIM_KEYS.items()
    ]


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
                definitions.extend(constraints(table))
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


def load_postgres(executable, data, connection_env):
    prefix = "bodega_ventas."
    types = {"int": "integer", "string": "text", "date": "date",
             "money": "numeric", "decimal": "numeric"}
    with TemporaryFile(mode="w+", encoding="utf-8", newline="") as script:
        script.write("BEGIN;\n")
        script.write("SELECT pg_advisory_xact_lock(hashtext('bodega_ventas'));\n")
        script.write(f"CREATE SCHEMA IF NOT EXISTS {prefix[:-1]};\n")
        for table in data:
            definitions = [f"{name} {types[kind]}" for name, kind in fields(table)]
            definitions.extend(constraints(table, prefix))
            script.write(f"CREATE TABLE IF NOT EXISTS {prefix}{table} ({', '.join(definitions)});\n")
        tables = ", ".join(prefix + table for table in data)
        script.write(f"TRUNCATE {tables};\n")
        writer = csv.writer(script)
        for table, rows in data.items():
            columns = ", ".join(name for name, _ in fields(table))
            text_columns = ", ".join(name for name, kind in fields(table) if kind == "string")
            options = f"FORMAT csv, FORCE_NOT_NULL ({text_columns})" if text_columns else "FORMAT csv"
            script.write(f"COPY {prefix}{table} ({columns}) FROM STDIN WITH ({options});\n")
            writer.writerows(rows)
            script.write("\\.\n")
        script.write("COMMIT;\n")
        script.flush()
        script.seek(0)
        subprocess.run(
            [executable, "-X", "-v", "ON_ERROR_STOP=1", "-f", "-"],
            stdin=script,
            env={**connection_env, "PGCLIENTENCODING": "UTF8"},
            check=True,
        )


def find_psql():
    executable = shutil.which("psql")
    if executable:
        return executable
    if os.name == "nt":
        install_dir = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "PostgreSQL"
        versions = sorted(
            (path for path in install_dir.glob("*") if path.name.isdecimal()),
            key=lambda path: int(path.name),
            reverse=True,
        )
        for version in versions:
            executable = version / "bin" / "psql.exe"
            if executable.is_file():
                return executable
    return "psql"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fuente", type=Path, default=ROOT / "fuente" / "AdventureWorks-oltp-install-script.zip")
    parser.add_argument("--destino", type=Path, default=ROOT / "datos")
    postgres = parser.add_mutually_exclusive_group()
    postgres.add_argument("--postgres", dest="postgres", action="store_true",
                          help="Exige la carga a PostgreSQL. Se activa automáticamente con una base configurada.")
    postgres.add_argument("--no-postgres", dest="postgres", action="store_false",
                          help="Solo genera los archivos locales.")
    parser.set_defaults(postgres=None)
    parser.add_argument("--psql", help="Ruta al ejecutable psql de PostgreSQL.")
    args = parser.parse_args()
    config = ConfigParser(interpolation=None)
    config.read(ROOT / "postgres.ini", encoding="utf-8")
    connection_env = os.environ.copy()
    if config.has_section("postgresql"):
        for field, variable in (
            ("host", "PGHOST"), ("port", "PGPORT"), ("user", "PGUSER"), ("database", "PGDATABASE")
        ):
            value = config.get("postgresql", field, fallback="")
            if value:
                connection_env[variable] = value
    database = connection_env.get("PGDATABASE")
    if args.postgres and not database:
        parser.error("--postgres requiere database en postgres.ini o la variable PGDATABASE")
    with ZipFile(args.fuente) as source:
        data, audit = transform(source)
    write_datamarts(args.destino, data, audit)
    if database and args.postgres is not False:
        try:
            load_postgres(args.psql or find_psql(), data, connection_env)
        except FileNotFoundError:
            sys.exit("No se encontró psql. Indica su ruta con --psql.")
        except subprocess.CalledProcessError:
            sys.exit("Falló la carga a PostgreSQL. Revisa el error de psql. Los archivos locales ya se generaron.")
    print(json.dumps(audit, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

