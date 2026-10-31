import requests
from bs4 import BeautifulSoup

PLUGIN_METADATA = {
    "name": "Search Web",
    "description": "Searches the web via DuckDuckGo and returns relevant snippet results with configurable max_results",
    "version": "1.1.0",
    "tags": ["web", "search", "duckduckgo", "internet"],
    "author": "KokertechAI",
    "requires": ["requests", "beautifulsoup4"],
    "permissions": ['network']
}

COMMAND_NAME = "SEARCH_WEB"
SCHEMA = {
    "action": "SEARCH_WEB",
    "query": "<search term here>",
    "max_results": "<optional integer, default 3, max 20>"
}


def _extract_text(elem) -> str:
    if elem is None:
        return ""
    t = getattr(elem, "text", None)
    if isinstance(t, str) and t.strip():
        return t.strip()
    get_text_fn = getattr(elem, "get_text", None)
    if callable(get_text_fn):
        try:
            val = elem.get_text(strip=True)
            if isinstance(val, str):
                return val.strip()
        except (TypeError, AttributeError):
            # graceful fallback for unextractable element
            pass
    return ""


def execute(intent_json):
    query = intent_json.get("query")
    if not query:
        return "❌ Missing 'query' for SEARCH_WEB."
        
    try:
        max_results = max(1, min(20, int(intent_json.get("max_results", 3))))
    except (ValueError, TypeError):
        max_results = 3
        
    try:
        url = f"https://html.duckduckgo.com/html/?q={query}"
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
        res = requests.get(url, headers=headers, timeout=10)
        soup = BeautifulSoup(res.text, 'html.parser')
        
        results = []
        for a in soup.find_all('a', class_='result__snippet'):
            txt = _extract_text(a)
            if txt:
                results.append(txt)
            
        return "\n".join(results[:max_results]) if results else "No clear results found."
    except (requests.RequestException, OSError, ValueError, RuntimeError, TypeError) as e:
        return f"❌ Search failed: {str(e)}"
