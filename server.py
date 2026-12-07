from __future__ import annotations

import asyncio
import hmac
import os
import re
import time
from typing import Any
from urllib.parse import quote

import httpx
import uvicorn
from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

load_dotenv()

APP_NAME = "Cell Therapy Literature Gateway"
USER_AGENT = os.getenv(
    "HTTP_USER_AGENT",
    "CellTherapyLiteratureGateway/0.1 (contact: configure NCBI_EMAIL or CROSSREF_MAILTO)",
)
NCBI_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
EUROPE_PMC_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"
CROSSREF_BASE = "https://api.crossref.org/works"
OPENALEX_BASE = "https://api.openalex.org/works"

DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$", re.IGNORECASE)
PMID_RE = re.compile(r"^\d{1,10}$")
PMCID_RE = re.compile(r"^PMC\d+$", re.IGNORECASE)


def normalize_doi(value: str) -> str:
    value = value.strip()
    value = re.sub(r"^https?://(dx\.)?doi\.org/", "", value, flags=re.I)
    value = re.sub(r"^doi:\s*", "", value, flags=re.I)
    if not DOI_RE.fullmatch(value):
        raise ValueError("Invalid DOI format")
    return value


def normalize_pmcid(value: str) -> str:
    value = value.strip().upper()
    if not PMCID_RE.fullmatch(value):
        raise ValueError("PMCID must look like PMC1234567")
    return value


def _limit_int(value: int, low: int, high: int, label: str) -> int:
    if not low <= value <= high:
        raise ValueError(f"{label} must be between {low} and {high}")
    return value


class NCBIRateLimiter:
    """Process-local conservative limiter for NCBI E-utilities."""

    def __init__(self, interval: float):
        self.interval = interval
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def wait(self) -> None:
        async with self._lock:
            delay = self.interval - (time.monotonic() - self._last)
            if delay > 0:
                await asyncio.sleep(delay)
            self._last = time.monotonic()


NCBI_LIMITER = NCBIRateLimiter(
    interval=0.11 if os.getenv("NCBI_API_KEY") else 0.36
)


async def _get_with_backoff(
    client: httpx.AsyncClient, url: str, params: dict[str, Any] | None = None
) -> httpx.Response:
    last_response = None
    for attempt in range(4):
        response = await client.get(url, params=params)
        if response.status_code != 429 and response.status_code < 500:
            response.raise_for_status()
            return response
        last_response = response
        if attempt == 3:
            response.raise_for_status()
        retry_after = response.headers.get("Retry-After")
        try:
            delay = min(float(retry_after), 30.0) if retry_after else 0.8 * (2 ** attempt)
        except ValueError:
            delay = 0.8 * (2 ** attempt)
        await asyncio.sleep(delay)
    assert last_response is not None
    last_response.raise_for_status()
    return last_response


async def get_json(
    client: httpx.AsyncClient, url: str, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    response = await _get_with_backoff(client, url, params)
    return response.json()


async def get_text(
    client: httpx.AsyncClient, url: str, params: dict[str, Any] | None = None
) -> str:
    response = await _get_with_backoff(client, url, params)
    return response.text


def ncbi_params(extra: dict[str, Any]) -> dict[str, Any]:
    params = dict(extra)
    email = os.getenv("NCBI_EMAIL")
    api_key = os.getenv("NCBI_API_KEY")
    if email:
        params["email"] = email
    if api_key:
        params["api_key"] = api_key
    params["tool"] = "CellTherapyLiteratureGateway"
    return params


mcp = MCPServer(
    APP_NAME,
    instructions=(
        "Search and retrieve scholarly metadata from PubMed, Europe PMC, Crossref, "
        "and OpenAlex. Report source database and access status. Metadata retrieval "
        "does not prove that a full text or supplement was inspected. Respect article "
        "licenses and API rate limits; never bypass paywalls."
    ),
)


@mcp.tool()
async def search_pubmed(
    query: str,
    max_results: int = 20,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    """Search PubMed using NCBI E-utilities and return PMID-linked summaries.

    Date values, when supplied, must be YYYY/MM/DD. Use PubMed query syntax,
    including MeSH terms, when appropriate.
    """
    _limit_int(max_results, 1, 100, "max_results")
    params: dict[str, Any] = {
        "db": "pubmed",
        "term": query,
        "retmode": "json",
        "retmax": max_results,
        "sort": "relevance",
    }
    if date_from or date_to:
        params.update({"datetype": "pdat"})
        if date_from:
            params["mindate"] = date_from
        if date_to:
            params["maxdate"] = date_to

    async with httpx.AsyncClient(timeout=30, headers={"User-Agent": USER_AGENT}) as client:
        await NCBI_LIMITER.wait()
        search = await get_json(
            client, f"{NCBI_BASE}/esearch.fcgi", ncbi_params(params)
        )
        ids = search.get("esearchresult", {}).get("idlist", [])
        if not ids:
            return {
                "database": "PubMed",
                "query": query,
                "count": int(search.get("esearchresult", {}).get("count", 0)),
                "results": [],
            }
        await NCBI_LIMITER.wait()
        summary = await get_json(
            client,
            f"{NCBI_BASE}/esummary.fcgi",
            ncbi_params({"db": "pubmed", "id": ",".join(ids), "retmode": "json"}),
        )

    result_map = summary.get("result", {})
    results = []
    for pmid in ids:
        item = result_map.get(pmid, {})
        results.append({
            "pmid": pmid,
            "title": item.get("title"),
            "authors": [
                a.get("name") for a in item.get("authors", []) if a.get("name")
            ],
            "journal": item.get("fulljournalname") or item.get("source"),
            "pubdate": item.get("pubdate"),
            "doi": next(
                (
                    x.get("value")
                    for x in item.get("articleids", [])
                    if x.get("idtype") == "doi"
                ),
                None,
            ),
            "pubmed_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
        })
    return {
        "database": "PubMed",
        "query": query,
        "count": int(search.get("esearchresult", {}).get("count", 0)),
        "returned": len(results),
        "results": results,
    }


@mcp.tool()
async def fetch_pubmed_record(pmid: str) -> dict[str, Any]:
    """Fetch one PubMed record in MEDLINE text format by PMID; this is not PMC full text."""
    pmid = pmid.strip()
    if not PMID_RE.fullmatch(pmid):
        raise ValueError("PMID must contain digits only")
    async with httpx.AsyncClient(timeout=30, headers={"User-Agent": USER_AGENT}) as client:
        await NCBI_LIMITER.wait()
        record = await get_text(
            client,
            f"{NCBI_BASE}/efetch.fcgi",
            ncbi_params({"db": "pubmed", "id": pmid, "rettype": "medline", "retmode": "text"}),
        )
    return {
        "database": "PubMed",
        "pmid": pmid,
        "record_format": "MEDLINE",
        "full_text_status": "metadata_and_abstract_record_only",
        "record": record,
    }


@mcp.tool()
async def search_europe_pmc(
    query: str,
    page_size: int = 20,
    page: int = 1,
    open_access_only: bool = False,
) -> dict[str, Any]:
    """Search Europe PMC and return core bibliographic metadata and OA indicators."""
    _limit_int(page_size, 1, 100, "page_size")
    _limit_int(page, 1, 1000, "page")
    q = query
    if open_access_only:
        q = f"({q}) AND OPEN_ACCESS:Y"
    async with httpx.AsyncClient(timeout=30, headers={"User-Agent": USER_AGENT}) as client:
        data = await get_json(
            client,
            f"{EUROPE_PMC_BASE}/search",
            {"query": q, "format": "json", "resultType": "core", "pageSize": page_size, "page": page},
        )
    results = []
    for item in data.get("resultList", {}).get("result", []):
        pmcid = item.get("pmcid")
        results.append({
            "source": item.get("source"),
            "id": item.get("id"),
            "pmid": item.get("pmid"),
            "pmcid": pmcid,
            "doi": item.get("doi"),
            "title": item.get("title"),
            "authorString": item.get("authorString"),
            "journalTitle": item.get("journalTitle"),
            "journalVolume": item.get("journalVolume"),
            "pubYear": item.get("pubYear"),
            "isOpenAccess": item.get("isOpenAccess"),
            "inEPMC": item.get("inEPMC"),
            "inPMC": item.get("inPMC"),
            "hasPDF": item.get("hasPDF"),
            "hasSuppl": item.get("hasSuppl"),
            "europe_pmc_url": (
                f"https://europepmc.org/article/MED/{item.get('pmid')}"
                if item.get("pmid") else None
            ),
        })
    return {
        "database": "Europe PMC",
        "query": q,
        "hit_count": int(data.get("hitCount", 0)),
        "page": page,
        "page_size": page_size,
        "results": results,
    }


@mcp.tool()
async def fetch_europe_pmc_full_text(pmcid: str) -> dict[str, Any]:
    """Retrieve Europe PMC fullTextXML for a PMCID when that record exposes it.

    Availability and reuse rights vary by article. This tool does not bypass
    publisher access controls and does not imply that every PMC article is reusable.
    """
    pmcid = normalize_pmcid(pmcid)
    async with httpx.AsyncClient(timeout=45, headers={"User-Agent": USER_AGENT}) as client:
        xml = await get_text(client, f"{EUROPE_PMC_BASE}/{pmcid}/fullTextXML")
    return {
        "database": "Europe PMC",
        "pmcid": pmcid,
        "format": "JATS XML",
        "retrieval_status": "retrieved",
        "license_check_required": True,
        "full_text_xml": xml,
    }


@mcp.tool()
async def crossref_lookup_doi(doi: str) -> dict[str, Any]:
    """Resolve a DOI through Crossref and return normalized publication metadata."""
    doi = normalize_doi(doi)
    mailto = os.getenv("CROSSREF_MAILTO")
    params = {"mailto": mailto} if mailto else None
    async with httpx.AsyncClient(timeout=30, headers={"User-Agent": USER_AGENT}) as client:
        data = await get_json(client, f"{CROSSREF_BASE}/{quote(doi, safe='')}", params)
    item = data.get("message", {})
    return {
        "database": "Crossref",
        "doi": item.get("DOI"),
        "title": item.get("title", []),
        "authors": [
            {
                "given": a.get("given"),
                "family": a.get("family"),
                "ORCID": a.get("ORCID"),
            }
            for a in item.get("author", [])
        ],
        "container_title": item.get("container-title", []),
        "publisher": item.get("publisher"),
        "published": item.get("published"),
        "published_online": item.get("published-online"),
        "published_print": item.get("published-print"),
        "type": item.get("type"),
        "url": item.get("URL"),
        "is_referenced_by_count": item.get("is-referenced-by-count"),
        "license": item.get("license", []),
    }


@mcp.tool()
async def search_openalex(
    query: str,
    per_page: int = 20,
    from_publication_date: str | None = None,
    to_publication_date: str | None = None,
) -> dict[str, Any]:
    """Search OpenAlex works with optional publication date bounds (YYYY-MM-DD)."""
    _limit_int(per_page, 1, 100, "per_page")
    params: dict[str, Any] = {"search": query, "per-page": per_page}
    date_filters = []
    if from_publication_date:
        date_filters.append(f"from_publication_date:{from_publication_date}")
    if to_publication_date:
        date_filters.append(f"to_publication_date:{to_publication_date}")
    if date_filters:
        params["filter"] = ",".join(date_filters)
    api_key = os.getenv("OPENALEX_API_KEY")
    if api_key:
        params["api_key"] = api_key
    mailto = os.getenv("CROSSREF_MAILTO")
    if mailto:
        params["mailto"] = mailto
    async with httpx.AsyncClient(timeout=30, headers={"User-Agent": USER_AGENT}) as client:
        data = await get_json(client, OPENALEX_BASE, params)
    results = []
    for item in data.get("results", []):
        results.append({
            "openalex_id": item.get("id"),
            "doi": item.get("doi"),
            "title": item.get("title") or item.get("display_name"),
            "publication_date": item.get("publication_date"),
            "type": item.get("type"),
            "cited_by_count": item.get("cited_by_count"),
            "authorships": [
                {
                    "author": a.get("author", {}).get("display_name"),
                    "institutions": [
                        i.get("display_name") for i in a.get("institutions", [])
                    ],
                }
                for a in item.get("authorships", [])
            ],
            "open_access": item.get("open_access"),
            "best_oa_location": item.get("best_oa_location"),
        })
    return {
        "database": "OpenAlex",
        "query": query,
        "count": data.get("meta", {}).get("count"),
        "returned": len(results),
        "results": results,
    }


@mcp.tool()
async def verify_doi(doi: str) -> dict[str, Any]:
    """Check whether a DOI resolves to a Crossref record and return its key metadata.

    This verifies Crossref registration metadata, not the scientific claims or
    the correctness of the cited paper's experimental results.
    """
    record = await crossref_lookup_doi(doi)
    return {
        "verification": "crossref_record_found" if record.get("doi") else "not_verified",
        "doi_input": doi,
        "crossref_record": record,
        "scope_limit": "Bibliographic DOI metadata only; original article and supplements must be inspected separately.",
    }


class BearerTokenMiddleware:
    """Minimal constant-time API-token gate for a single-tenant deployment."""

    def __init__(self, app, token: str):
        self.app = app
        self.token = token.encode("utf-8")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path == "/health":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        auth = headers.get(b"authorization", b"").decode("latin1")
        supplied = auth[7:].strip().encode("utf-8") if auth.lower().startswith("bearer ") else b""
        if not supplied or not hmac.compare_digest(supplied, self.token):
            body = b'{"error":"unauthorized"}'
            await send({
                "type": "http.response.start",
                "status": 401,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
            })
            await send({"type": "http.response.body", "body": body})
            return

        await self.app(scope, receive, send)


@mcp.custom_route("/health", methods=["GET"])
async def health(_request):
    from starlette.responses import JSONResponse
    return JSONResponse({"status": "ok", "service": "cell-therapy-literature-mcp"})


def build_app():
    token = os.getenv("MCP_API_TOKEN", "")
    if len(token) < 32:
        raise RuntimeError("MCP_API_TOKEN must be set to a random value of at least 32 characters")

    public_host = (
        os.getenv("MCP_PUBLIC_HOST")
        or os.getenv("RENDER_EXTERNAL_HOSTNAME")
        or "localhost"
    ).strip()
    allowed_hosts = [public_host, f"{public_host}:*"]
    transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts,
        allowed_origins=[],
    )
    inner = mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=transport_security,
    )
    return BearerTokenMiddleware(inner, token)


app = build_app()


if __name__ == "__main__":
    uvicorn.run(
        "server:app",
        host="0.0.0.0",
        port=int(os.getenv("PORT", "10000")),
        proxy_headers=False,
    )
