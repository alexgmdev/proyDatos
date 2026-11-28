"""Genera las definiciones de texto del informe y del modelo Power BI."""
import hashlib
import json
import uuid

from etl import DIM_KEYS, MARTS, ROOT, fields


BASE = "https://developer.microsoft.com/json-schemas/fabric/"
NAME = "AdventureWorks"
REPORT = ROOT / f"{NAME}.Report"
MODEL = ROOT / f"{NAME}.SemanticModel"
DEFINITION = REPORT / "definition"
NAVY = "#102B42"
MUTED = "#426076"
TEAL = "#007E77"
CANVAS = "#EFF5F8"
WHITE = "#FFFFFF"
CURRENCY = '"USD "#,0.00'
MEASURES = {
    "Ventas netas": ("SUM(Ventas[VentaNeta])", CURRENCY),
    "Ventas brutas": ("SUM(Ventas[VentaBruta])", CURRENCY),
    "Descuentos": ("SUM(Ventas[Descuento])", CURRENCY),
    "Pedidos": ("DISTINCTCOUNT(Ventas[PedidoId])", "#,0"),
    "Unidades vendidas": ("SUM(Ventas[Unidades])", "#,0"),
    "Ticket promedio": ("DIVIDE([Ventas netas], [Pedidos])", CURRENCY),
    "Ventas Internet": ('CALCULATE([Ventas netas], KEEPFILTERS(Ventas[Canal] = "Internet"))', CURRENCY),
    "Ventas Revendedores": ('CALCULATE([Ventas netas], KEEPFILTERS(Ventas[Canal] = "Revendedores"))', CURRENCY),
    "% descuento": ("DIVIDE([Descuentos], [Ventas brutas])", "0.0%"),
}


def save(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content + "\n", encoding="utf-8")


def write_json(path, schema, **values):
    save(path, json.dumps({"$schema": BASE + schema + "/schema.json", **values},
                          ensure_ascii=False, indent=2))


def report_json(path, schema, **values):
    write_json(DEFINITION / path, "item/report/definition/" + schema, **values)


def ident(text):
    return hashlib.sha1(text.encode()).hexdigest()[:20]


def m_string(value):
    return '"' + value.replace('"', '""') + '"'


def make_model(data_folder):
    folder = MODEL / "definition"
    write_json(MODEL / "definition.pbism", "item/semanticModel/definitionProperties/1.0.0", version="4.2")
    save(folder / "database.tmdl", "database\n\tcompatibilityLevel: 1604")
    names = [*DIM_KEYS, "Ventas"]
    save(folder / "model.tmdl", "\n".join([
        "model Model", "\tculture: es-CO", "\tsourceQueryCulture: en-US",
        "\tdefaultPowerBIDataSourceVersion: powerBI_V3", "",
        "\tannotation __PBI_TimeIntelligenceEnabled = 0", "",
        "\tannotation PBI_QueryOrder = " + json.dumps(["CarpetaDatos", *names]),
        "", *(f"ref table {name}" for name in names),
    ]))
    save(folder / "expressions.tmdl",
         f'expression CarpetaDatos = {m_string(str(data_folder))} meta '
         '[IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]')
    model_kind = {"int": "int64", "date": "dateTime", "money": "double",
                  "decimal": "double", "string": "string"}
    power_query_kind = {"int": "Int64.Type", "date": "type date", "money": "type number",
                        "decimal": "type number", "string": "type text"}
    for table in names:
        columns = fields("InternetSales" if table == "Ventas" else table)
        lines = [f"table {table}"]
        if table == "Cliente":
            lines.append("\tisHidden")
        if table == "Fecha":
            lines.append("\tdataCategory: Time")
        if table == "Ventas":
            for label, (dax, fmt) in MEASURES.items():
                lines.extend(["", f"\tmeasure '{label}' = {dax}", f"\t\tformatString: {fmt}"])
        for name, kind in columns:
            lines.extend(["", f"\tcolumn {name}", f"\t\tdataType: {model_kind[kind]}",
                          f"\t\tsourceColumn: {name}", "\t\tsummarizeBy: none"])
            if name.endswith("Id") or (table == "Ventas" and name != "Canal"):
                lines.append("\t\tisHidden")
            if kind == "date":
                lines.append("\t\tformatString: yyyy-MM-dd")
            if table == "Fecha" and name == "Fecha":
                lines.append("\t\tisKey")
            category = {"Pais": "Country", "Ciudad": "City", "Estado": "StateOrProvince"}.get(name)
            if category:
                lines.append(f"\t\tdataCategory: {category}")
        typed = ", ".join(f'{{"{name}", {power_query_kind[kind]}}}' for name, kind in columns)
        sources = list(MARTS) if table == "Ventas" else [table]
        query = [
            '    Leer = (nombre as text) as table =>',
            '        Table.PromoteHeaders(Csv.Document(File.Contents(CarpetaDatos & "\\" & nombre & ".csv"),',
            '            [Delimiter=",", Encoding=65001, QuoteStyle=QuoteStyle.Csv]), [PromoteAllScalars=true]),',
            "    Origen = " + ("Table.Combine({Leer(\"InternetSales\"), Leer(\"ResellerSales\")})"
                              if len(sources) == 2 else f'Leer("{table}")') + ",",
            f'    Tipos = Table.TransformColumnTypes(Origen, {{{typed}}}, "en-US")',
        ]
        lines.extend(["", f"\tpartition {table} = m", "\t\tmode: import",
                      "\t\tsource =", "\t\t\t\tlet",
                      *("\t\t\t\t" + line for line in query), "\t\t\t\tin", "\t\t\t\t    Tipos"])
        save(folder / "tables" / f"{table}.tmdl", "\n".join(lines))
    relationships = []
    for dim, key in DIM_KEYS.items():
        rid = uuid.uuid5(uuid.NAMESPACE_URL, f"AdventureWorks/{dim}/{key}")
        relationships.append(f"relationship {rid}\n\tfromColumn: Ventas.{key}\n\ttoColumn: {dim}.{key}")
    save(folder / "relationships.tmdl", "\n\n".join(relationships))


def literal(value):
    if isinstance(value, bool):
        value = str(value).lower()
    elif isinstance(value, int):
        value = f"{value}D"
    else:
        value = "'" + value.replace("'", "''") + "'"
    return {"expr": {"Literal": {"Value": value}}}


def color(value):
    return {"solid": {"color": literal(value)}}


def prop(**properties):
    return [{"properties": {k: v if isinstance(v, dict) else literal(v) for k, v in properties.items()}}]


def field(table, name):
    kind = "Measure" if table == "Ventas" and name in MEASURES else "Column"
    return {kind: {"Expression": {"SourceRef": {"Entity": table}}, "Property": name}}


def projection(table, name):
    return {"field": field(table, name), "queryRef": f"{table}.{name}", "nativeQueryRef": name}


class Page:
    def __init__(self, title, subtitle, height=920, tab=None):
        self.id = ident(title)
        self.index = 0
        self.path = f"pages/{self.id}"
        report_json(f"{self.path}/page.json", "page/2.1.0", name=self.id, displayName=tab or title,
                    displayOption="FitToWidth", width=1440, height=height,
                    objects={"background": prop(color=color(CANVAS), transparency=0)})
        self.text("AdventureWorks  /  Inteligencia comercial", (32, 13, 670, 36), 20, WHITE, NAVY)
        self.add("pageNavigator", (768, 10, 640, 42), chrome={
            "background": prop(show=True, color=color(WHITE), transparency=0),
            "border": prop(show=True, radius=8, color=color(WHITE)),
        })
        self.text(title, (32, 77, 1100, 47), 35, NAVY)
        self.text(subtitle, (33, 126, 1340, 31), 16, MUTED)

    def add(self, kind, rect, *, title=None, roles=None, objects=None, chrome=None, sort=None):
        x, y, w, h = rect
        self.index += 1
        visual_id = ident(f"{self.id}-{self.index}")
        visual = {"visualType": kind}
        if roles:
            query = {role: {"projections": [projection(*pair) for pair in bindings]}
                     for role, bindings in roles.items()}
            visual["query"] = {"queryState": query}
            if sort:
                table, name, direction = sort
                visual["query"]["sortDefinition"] = {
                    "sort": [{"field": field(table, name), "direction": direction}]}
        if objects:
            visual["objects"] = objects
        if chrome is None:
            chrome = {
                "background": prop(show=True, color=color(WHITE), transparency=0),
                "border": prop(show=True, color=color("#D7E4EB"), radius=12),
            }
        if title:
            chrome.update(title=prop(show=True, text=title, fontColor=color(NAVY), fontSize=13),
                          subTitle=prop(show=False))
        visual["visualContainerObjects"] = chrome
        index = self.index * 1000
        report_json(f"{self.path}/visuals/{visual_id}/visual.json", "visualContainer/2.9.0",
                    name=visual_id, position=dict(x=x, y=y, width=w, height=h, z=index, tabOrder=index),
                    visual=visual)

    def text(self, value, rect, size, ink, bg=None):
        paragraphs = [{"textRuns": [{"value": value, "textStyle": {
            "fontFamily": "Segoe UI Semibold", "fontSize": f"{size}px", "color": ink}}]}]
        self.add("textbox", rect, objects={"general": [{"properties": {"paragraphs": paragraphs}}]},
                 chrome={"background": prop(show=bool(bg), color=color(bg or WHITE), transparency=0),
                         "border": prop(show=False)})

    def filters(self, items, y=172):
        width = (1376 - 12 * (len(items) - 1)) // len(items)
        for i, (label, table, col) in enumerate(items):
            self.add("slicer", (32 + i * (width + 12), y, width, 80),
                     roles={"Values": [(table, col)]},
                     objects={"data": prop(mode="Dropdown"), "header": prop(show=True, text=label)})

    def card(self, label, x, y, w):
        self.add("card", (x, y, w, 108), roles={"Values": [("Ventas", label)]},
                 objects={"labels": prop(color=color(TEAL), fontSize=27, labelDisplayUnits=0),
                          "categoryLabels": prop(show=True, color=color(MUTED), fontSize=12)})

    def chart(self, kind, label, category, rect, *measures, chronological=False):
        values = [("Ventas", name) for name in measures]
        series_colors = ([TEAL, "#638BE0"] if len(measures) > 1 else [TEAL])
        objects = {
            "categoryAxis": prop(showAxisTitle=False, labelColor=color(MUTED)),
            "valueAxis": prop(showAxisTitle=False, labelColor=color(MUTED)),
            "dataPoint": prop(defaultColor=color(series_colors[0])),
        }
        if len(measures) > 1:
            objects["dataPoint"] = [
                {"selector": {"metadata": f"Ventas.{name}"}, "properties": {"fill": color(ink)}}
                for name, ink in zip(measures, series_colors)]
            objects["legend"] = prop(show=True, position="Top")
        sort = (*category, "Ascending") if chronological else (*values[0], "Descending")
        self.add(kind, rect, title=label, roles={"Category": [category], "Y": values},
                 objects=objects, sort=sort)


def make_report():
    write_json(ROOT / f"{NAME}.pbip", "pbip/pbipProperties/1.0.0", version="1.0",
               artifacts=[{"report": {"path": REPORT.name}}], settings={"enableAutoRecovery": True})
    write_json(REPORT / "definition.pbir", "item/report/definitionProperties/2.0.0", version="4.0",
               datasetReference={"byPath": {"path": f"../{MODEL.name}"}})
    report_json("version.json", "versionMetadata/1.0.0", version="2.0.0")
    report_json("report.json", "report/3.3.0", themeCollection={"baseTheme": {
        "name": "CY26SU10",
        "reportVersionAtImport": {"visual": "2.9.0", "page": "2.1.0", "report": "3.3.0"},
        "type": "SharedResources",
    }})

    year = ("Año", "Fecha", "Anio")
    quarter = ("Trimestre", "Fecha", "PeriodoTrimestre")
    month = ("Mes", "Fecha", "PeriodoMes")
    country = ("País de envío", "Geografia", "Pais")
    city = ("Ciudad de envío", "Geografia", "CiudadCompleta")
    channel = ("Canal", "Ventas", "Canal")
    branch = ("Sucursal", "Sucursal", "Sucursal")
    product = ("Producto", "Producto", "Producto")
    category = ("Categoría", "Producto", "Categoria")
    promo = ("Promoción", "Promocion", "Promocion")

    home = Page("Resumen", "Ventas por canal, periodo y destino de envío. Importes en USD.")
    home.filters([year, quarter, month, channel, country, city])
    for index, label in enumerate(["Ventas netas", "Pedidos", "Unidades vendidas", "Ticket promedio"]):
        home.card(label, 32 + index * 348, 270, 332)
    home.chart("lineChart", "Ventas netas mensuales por canal", ("Fecha", "PeriodoMes"),
               (32, 397, 882, 282), "Ventas Internet", "Ventas Revendedores", chronological=True)
    home.chart("barChart", "Ventas netas por país de envío", ("Geografia", "Pais"),
               (930, 397, 478, 282), "Ventas netas")
    home.chart("columnChart", "Ventas netas por categoría", ("Producto", "Categoria"),
               (32, 695, 678, 195), "Ventas netas")
    home.chart("columnChart", "Ventas netas por canal", ("Ventas", "Canal"),
               (726, 695, 682, 195), "Ventas netas")

    period = Page("Tiempo", "Compara la evolución anual, trimestral y mensual con los mismos filtros.")
    period.filters([year, quarter, month, channel, country, category])
    period.chart("columnChart", "Ventas anuales", ("Fecha", "Anio"), (32, 270, 678, 260),
                 "Ventas netas", chronological=True)
    period.chart("columnChart", "Ventas trimestrales", ("Fecha", "PeriodoTrimestre"), (726, 270, 682, 260),
                 "Ventas netas", chronological=True)
    period.chart("lineChart", "Ventas mensuales por canal", ("Fecha", "PeriodoMes"), (32, 546, 1376, 344),
                 "Ventas Internet", "Ventas Revendedores", chronological=True)

    geo = Page("Sucursales y geografía", "Las sucursales representan a los revendedores. País y ciudad se toman de la dirección de envío.", tab="Sucursales")
    geo.filters([year, quarter, month, channel, country, city, branch])
    geo.chart("barChart", "Ventas por sucursal", ("Sucursal", "Sucursal"), (32, 270, 683, 620),
              "Ventas Revendedores")
    geo.chart("barChart", "Ventas por país de envío", ("Geografia", "Pais"), (731, 270, 677, 275),
              "Ventas netas")
    geo.chart("barChart", "Ventas por ciudad de envío", ("Geografia", "CiudadCompleta"),
              (731, 561, 677, 329), "Ventas netas")

    products = Page("Productos y promociones", "Explora el importe vendido, el descuento aplicado y los productos de cada canal.", tab="Promociones")
    products.filters([year, quarter, month, channel, category, product, promo])
    for index, label in enumerate(["Ventas brutas", "Descuentos", "Ventas netas", "% descuento"]):
        products.card(label, 32 + index * 348, 270, 332)
    products.chart("barChart", "Ventas netas por producto", ("Producto", "Producto"),
                   (32, 397, 675, 493), "Ventas netas")
    products.chart("barChart", "Ventas netas por promoción", ("Promocion", "Promocion"),
                   (723, 397, 685, 238), "Ventas netas")
    products.chart("barChart", "Importe descontado por promoción", ("Promocion", "Promocion"),
                   (723, 651, 685, 239), "Descuentos")

    report_json("pages/pages.json", "pagesMetadata/1.0.0", pageOrder=[
        home.id, period.id, geo.id, products.id], activePageName=home.id)


if __name__ == "__main__":
    make_model(ROOT / "datos")
    make_report()
