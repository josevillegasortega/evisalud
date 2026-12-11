from http.server import BaseHTTPRequestHandler
import urllib.parse
import urllib.request
import json
import re

EMAIL = "evaluador@evisalud.org"
HEADERS = {
    "User-Agent": f"Evisalud-INSPECT-SR/1.1.2 (mailto:{EMAIL})",
    "Accept": "application/json",
}


def fetch_json(url, params=None, timeout=7):
    if params:
        query_string = urllib.parse.urlencode(params)
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{query_string}"
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status == 200:
            return json.loads(resp.read().decode("utf-8"))
    return None


def clean_doi(raw_doi):
    if not raw_doi:
        return None
    doi = urllib.parse.unquote(raw_doi).strip()
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi, flags=re.IGNORECASE)
    doi = re.sub(r"^doi:\s*", "", doi, flags=re.IGNORECASE)
    doi = doi.rstrip(".,;)]}> \t\n\r")
    return doi if doi.startswith("10.") else None


def evaluate_domain_1(raw_doi, title):
    doi = clean_doi(raw_doi)
    oa_work = None

    try:
        if doi:
            enc = urllib.parse.quote(doi, safe="/")
            oa_work = fetch_json(
                f"https://api.openalex.org/works/https://doi.org/{enc}",
                params={"mailto": EMAIL},
            )
        if not oa_work and title:
            data = fetch_json(
                "https://api.openalex.org/works",
                params={"search": title.strip()[:250], "per-page": 1, "mailto": EMAIL},
            )
            res = data.get("results", []) if data else []
            if res:
                oa_work = res[0]
                if not doi and oa_work.get("doi"):
                    doi = clean_doi(oa_work["doi"])
    except Exception:
        oa_work = None

    cr_msg = None
    if doi:
        try:
            enc_cr = urllib.parse.quote(doi, safe="")
            cr_data = fetch_json(f"https://api.crossref.org/works/{enc_cr}")
            if cr_data:
                cr_msg = cr_data.get("message", {})
        except Exception:
            cr_msg = None

    # 1.1 Retracción
    oa_ret = bool(oa_work.get("is_retracted")) if oa_work else None
    cr_upd = (cr_msg.get("update-to") or []) if cr_msg else []
    cr_rel = (cr_msg.get("relation") or {}) if cr_msg else {}
    cr_ret = (
        any("retract" in u.get("type", "").lower() for u in cr_upd)
        or ("is-retracted-by" in cr_rel)
    ) if cr_msg else None

    if oa_ret is True or cr_ret is True:
        c1_1, ev1_1 = "[YES]", f"Retracción confirmada en bases bibliográficas para DOI {doi}."
    elif oa_ret is False or cr_ret is False:
        fuentes = []
        if oa_ret is False:
            fuentes.append("OpenAlex (is_retracted=false)")
        if cr_ret is False:
            fuentes.append("Crossref (sin avisos de retracción)")
        c1_1, ev1_1 = "[NO]", f"Verificado sin retracción en {', '.join(fuentes)}."
    else:
        c1_1, ev1_1 = "[UNCLEAR]", "Registro no localizado en OpenAlex ni Crossref."

    # 1.2 Expresión de preocupación
    if cr_msg is not None:
        notice = any(
            k in u.get("type", "").lower()
            for u in cr_upd
            for k in ("concern", "withdraw", "retract")
        ) or any(k in cr_rel for k in ("has-expression-of-concern", "is-retracted-by"))
        c1_2 = "[YES]" if notice else "[NO]"
        ev1_2 = (
            f"Crossref Crossmark reporta aviso: {cr_upd}."
            if notice
            else "Crossref Crossmark verificado sin expresiones de preocupación ni avisos relevantes."
        )
    elif oa_ret is False:
        c1_2, ev1_2 = "[NO]", "Verificado en OpenAlex sin marcas de aviso post-publicación."
    else:
        c1_2, ev1_2 = "[UNCLEAR]", "Sin metadatos disponibles para verificar avisos post-publicación."

    # 1.3 Historial de retracciones de autores clave
    if oa_work:
        authorships = oa_work.get("authorships", [])
        targets = {}
        if authorships:
            for idx in (0, len(authorships) - 1):
                auth = authorships[idx].get("author", {})
                if auth.get("id"):
                    targets[auth["id"]] = auth.get("display_name", "Autor")
            for a in authorships:
                if a.get("is_corresponding") and a.get("author", {}).get("id"):
                    targets[a["author"]["id"]] = a["author"].get("display_name", "Autor")

        retracted_notes, clean_notes = [], []
        for full_id, name in targets.items():
            aid = full_id.split("/")[-1]
            try:
                adata = fetch_json(
                    "https://api.openalex.org/works",
                    params={
                        "filter": f"authorships.author.id:{aid},is_retracted:true",
                        "per-page": 2,
                        "mailto": EMAIL,
                    },
                )
                if adata:
                    cnt = adata.get("meta", {}).get("count", 0)
                    if cnt > 0:
                        obras = [w.get("title", "Sin título") for w in adata.get("results", [])]
                        retracted_notes.append(f"{name} ({aid}) tiene {cnt} obra(s) retractada(s): {obras}")
                    else:
                        clean_notes.append(f"{name} (0 retracciones)")
            except Exception:
                continue

        if retracted_notes:
            c1_3, ev1_3 = "[YES]", "; ".join(retracted_notes)
        elif clean_notes:
            c1_3, ev1_3 = "[NO]", f"Verificado en OpenAlex sin retracciones previas: {', '.join(clean_notes)}."
        else:
            c1_3, ev1_3 = "[UNCLEAR]", "No se pudieron consultar los identificadores de autores en OpenAlex."
    else:
        c1_3, ev1_3 = "[UNCLEAR]", "Sin registro en OpenAlex para verificar historial de autores."

    juicio = (
        "Serious concerns"
        if "[YES]" in (c1_1, c1_2, c1_3)
        else ("No concerns" if all(c == "[NO]" for c in (c1_1, c1_2, c1_3)) else "Some concerns")
    )
    estudio = (oa_work.get("title") if oa_work else None) or title or "No especificado"

    return (
        f"=== VERIFICACIÓN DOMINIO 1 (INSPECT-SR v1.1.2) ===\n"
        f"Estudio: {estudio}\n"
        f"DOI verificado: {doi or 'No disponible'}\n"
        f"- 1.1 Retracción asociada: {c1_1} | Evidencia: {ev1_1}\n"
        f"- 1.2 Expresión de preocupación / aviso: {c1_2} | Evidencia: {ev1_2}\n"
        f"- 1.3 Otros estudios retractados del equipo: {c1_3} | Evidencia: {ev1_3}\n"
        f"=> JUICIO DEL DOMINIO 1: {juicio}\n"
    )


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            parsed = urllib.parse.urlparse(self.path)
            params = urllib.parse.parse_qs(parsed.query)
            doi = params.get("doi", [None])[0]
            title = params.get("title", [None])[0]

            if not doi and not title:
                body = "Uso: /api/check?doi=10.xxxx/xxxx o /api/check?title=Titulo+del+estudio"
            else:
                body = evaluate_domain_1(doi, title)
        except Exception as exc:
            body = f"Error controlado: {type(exc).__name__}: {exc}"

        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body.encode("utf-8"))
