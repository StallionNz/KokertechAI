import time
import logging
import urllib.parse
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
    "max_results": "<optional integer, default 5, max 20>"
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
        max_results = max(1, min(20, int(intent_json.get("max_results", 5))))
    except (ValueError, TypeError):
        max_results = 5
        
    try:
        encoded_query = urllib.parse.quote_plus(str(query))
        url = f"https://html.duckduckgo.com/html/?q={encoded_query}"
        user_agents = [
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15",
        ]
        res = None
        max_attempts = 3
        for attempt in range(max_attempts):
            headers = {"User-Agent": user_agents[attempt % len(user_agents)]}
            try:
                res = requests.get(url, headers=headers, timeout=10)
                if res.status_code in (202, 429) and attempt < max_attempts - 1:
                    time.sleep(0.1 * (attempt + 1))
                    continue
                res.raise_for_status()
                break
            except requests.RequestException as err:
                if attempt < max_attempts - 1:
                    logging.getLogger("SearchWebPlugin").debug(f"Search request retry {attempt + 1}: {err}")
                    time.sleep(0.1 * (attempt + 1))
                else:
                    raise

        soup = BeautifulSoup(res.text, 'html.parser')
        
        results = []
        for a in soup.find_all('a', class_='result__snippet'):
            txt = _extract_text(a)
            if txt:
                results.append(txt)
            
        return "\n".join(results[:max_results]) if results else "No clear results found."
    except (requests.RequestException, OSError, ValueError, RuntimeError, TypeError) as e:
        return f"❌ Search failed: {str(e)}"
