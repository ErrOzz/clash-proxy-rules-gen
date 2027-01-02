import os
import urllib.parse
import base64
import requests
import yaml
import json
from typing import Dict, Any
from logger import log

def decode_base64_subs(encoded_text):
    """
    Decodes Base64 subscription data, handling missing padding.
    """
    encoded_text = encoded_text.strip()
    padding = len(encoded_text) % 4
    if padding:
        encoded_text += "=" * (4 - padding)
    try:
        return base64.b64decode(encoded_text).decode('utf-8')
    except Exception as e:
        print(f"❌ Base64 decode error: {e}")
        return ""

def parse_vless_url(url, fallback_name="Proxy"):
    """
    Universal parser for vless:// URLs mapping Xray parameters to Clash Meta config.
    Supports TLS, Reality, ws, grpc, and xhttp.
    """
    url = url.strip()
    if not url.startswith("vless://"):
        return None

    url = url[8:]
    
    name = fallback_name
    if '#' in url:
        url, encoded_name = url.split('#', 1)
        name = urllib.parse.unquote(encoded_name).strip()

    if '@' not in url:
        return None
    uuid, host_and_params = url.split('@', 1)

    if '?' not in host_and_params:
        host_port = host_and_params
        params_str = ""
    else:
        host_port, params_str = host_and_params.split('?', 1)

    host, port = host_port.split(':', 1)
    query = urllib.parse.parse_qs(params_str)

    # Base proxy configuration (Explicitly typed as Dict[str, Any] to satisfy VSCode)
    proxy: Dict[str, Any] = {
        'name': name,
        'type': 'vless',
        'server': host,
        'port': int(port),
        'uuid': uuid,
        'udp': True,
        'encryption': query.get('encryption', ['none'])[0]
    }

    if 'flow' in query:
        # Use direct key access since we already checked it exists
        proxy['flow'] = query['flow'][0]

    network = query.get('type', ['tcp'])[0]
    proxy['network'] = network

    # TLS and Reality mapping
    security = query.get('security', ['none'])[0]
    if security in ['tls', 'reality']:
        proxy['tls'] = True
        proxy['skip-cert-verify'] = True
        
        if 'sni' in query:
            proxy['servername'] = query['sni'][0]
            
        if 'fp' in query:
            proxy['client-fingerprint'] = query['fp'][0]
            
        if 'alpn' in query:
            alpn_raw = query['alpn'][0]
            proxy['alpn'] = alpn_raw.split(',') if ',' in alpn_raw else [alpn_raw]

    # Reality specific options
    if security == 'reality':
        reality_opts: Dict[str, Any] = {
            'support-x25519mlkem768': True
        }
        if 'pbk' in query:
            reality_opts['public-key'] = query['pbk'][0]
        if 'sid' in query:
            reality_opts['short-id'] = query['sid'][0]
            
        proxy['reality-opts'] = reality_opts

    # Transports mapping (ws, grpc, xhttp)
    if network == 'ws':
        ws_opts: Dict[str, Any] = {}
        if 'path' in query:
            ws_opts['path'] = urllib.parse.unquote(query['path'][0])
        if 'host' in query:
            ws_opts['headers'] = {'Host': urllib.parse.unquote(query['host'][0])}
        proxy['ws-opts'] = ws_opts
            
    elif network == 'grpc':
        grpc_opts: Dict[str, Any] = {}
        if 'serviceName' in query:
            grpc_opts['grpc-service-name'] = urllib.parse.unquote(query['serviceName'][0])
        proxy['grpc-opts'] = grpc_opts
            
    elif network == 'xhttp':
        xhttp_opts: Dict[str, Any] = {}
        if 'path' in query:
            xhttp_opts['path'] = urllib.parse.unquote(query['path'][0])
        if 'host' in query:
            xhttp_opts['headers'] = {'Host': urllib.parse.unquote(query['host'][0])}
        if 'mode' in query:
            xhttp_opts['mode'] = urllib.parse.unquote(query['mode'][0])
        proxy['xhttp-opts'] = xhttp_opts

    return proxy

def fetch_and_parse(url, is_base64=False, prefix="Node"):
    """
    Fetches subscription from HTTP/HTTPS URL and parses proxies.
    """
    if not url:
        return []
        
    try:
        response = requests.get(url, timeout=10)
        response.raise_for_status()
        raw_text = response.text

        if is_base64:
            raw_text = decode_base64_subs(raw_text)

        proxies = []
        lines = raw_text.splitlines()
        
        # Used for numbering anonymous nodes
        idx = 1 
        for line in lines:
            line = line.strip()
            if not line:
                continue
                
            proxy_conf = parse_vless_url(line, fallback_name=f"{prefix} {idx}")
            if proxy_conf:
                proxies.append(proxy_conf)
                idx += 1
                
        return proxies
    except Exception as e:
        log(f"⚠️ Error fetching {url}: {e}")
        return []

def load_providers_config(base_dir=None):
    """
    Loads .providers.yaml and returns the providers dict (or empty dict).
    """
    if base_dir is None:
        base_dir = os.path.dirname(os.path.abspath(__file__))
    providers_file = os.path.join(base_dir, '.providers.yaml')
    if not os.path.exists(providers_file):
        return {}
    try:
        with open(providers_file, 'r', encoding='utf-8') as f:
            config = yaml.safe_load(f) or {}
        return config.get('providers', {}) or {}
    except Exception as e:
        log(f"❌ Error loading .providers.yaml: {e}")
        return {}

def _safe_provider_id(name, index=0):
    """
    Produces a safe ASCII/slug filename & key for Mihomo proxy-providers.
    """
    ascii_part = ''.join(c.lower() if c.isascii() and c.isalnum() else '_' for c in name)
    ascii_part = '_'.join(part for part in ascii_part.split('_') if part)
    if not ascii_part:
        ascii_part = f"provider_{index + 1}"
    return ascii_part

def get_remote_providers(base_dir=None):
    """
    Returns remote proxy-providers metadata derived from .providers.yaml.
    Providers default to mode='remote' unless explicitly set to mode='static'.
    Returns a dict:
      {
        provider_display_name: [
          {
            'id': '<safe_id>',
            'url': 'https://...',
            'path': './proxy_providers/<safe_id>.yaml',
            'interval': 1800,
            'health_check': {...},
            'header': {...} (optional),
          },
          ...
        ]
      }
    """
    providers_config = load_providers_config(base_dir)
    remote = {}
    used_ids = set()

    for p_idx, (provider_name, settings) in enumerate(providers_config.items()):
        settings = settings or {}
        mode = str(settings.get('mode', 'remote')).lower()
        if mode != 'remote':
            continue

        urls = [u for u in (settings.get('urls') or []) if u]
        if not urls:
            continue

        interval = int(settings.get('interval', 43200))
        default_hc = {
            'enable': True,
            'url': 'http://www.gstatic.com/generate_204',
            'interval': 300,
            'lazy': True,
        }
        health_check = settings.get('health_check', default_hc)
        header = settings.get('header')

        base_id = _safe_provider_id(provider_name, p_idx)
        entries = []
        for u_idx, url in enumerate(urls):
            candidate = base_id if len(urls) == 1 else f"{base_id}_{u_idx + 1}"
            unique_id = candidate
            suffix = 2
            while unique_id in used_ids:
                unique_id = f"{candidate}_{suffix}"
                suffix += 1
            used_ids.add(unique_id)

            entry = {
                'id': unique_id,
                'url': url,
                'path': f"./proxy_providers/{unique_id}.yaml",
                'interval': interval,
                'health_check': health_check,
            }
            if header:
                entry['header'] = header
            entries.append(entry)

        if entries:
            remote[provider_name] = entries

    return remote

def update_extra_servers(verbose=False):
    """
    Reads providers.yaml, fetches subscriptions ONLY for providers with mode='static'.
    Providers with mode='remote' (the default) are consumed directly by Clash clients
    via proxy-providers and are skipped here.
    If a static provider fails, falls back to existing nodes.
    Saves to extra_servers.yaml only if there are technical changes.
    """
    base_dir = os.path.dirname(os.path.abspath(__file__))
    providers_file = os.path.join(base_dir, '.providers.yaml')
    output_file = os.path.join(base_dir, 'extra_servers.yaml')

    if not os.path.exists(providers_file):
        return False

    # 1. Load existing extra_servers.yaml if it exists for fallback purposes
    existing_servers = {}
    if os.path.exists(output_file):
        try:
            with open(output_file, 'r', encoding='utf-8') as f:
                existing_servers = yaml.safe_load(f) or {}
        except Exception:
            pass

    providers_config = load_providers_config(base_dir)
    extra_servers = {}

    for provider_name, settings in providers_config.items():
        settings = settings or {}
        mode = str(settings.get('mode', 'remote')).lower()
        if mode != 'static':
            if verbose:
                log(f"⏭️ Skipping [{provider_name}] (mode={mode}, handled by client proxy-providers).")
            continue

        is_base64 = settings.get('type') == 'base64'
        urls = settings.get('urls', [])
        provider_proxies = []
        
        for url in urls:
            nodes = fetch_and_parse(url, is_base64=is_base64, prefix=provider_name)
            if nodes:
                provider_proxies.extend(nodes)
                
        # 2. Fallback logic: if nothing was downloaded, use existing nodes
        if provider_proxies:
            extra_servers[provider_name] = provider_proxies
            if verbose:
                log(f"✅ Loaded {len(provider_proxies)} nodes for [{provider_name}].")
        else:
            if provider_name in existing_servers:
                extra_servers[provider_name] = existing_servers[provider_name]
                log(f"⚠️ Provider [{provider_name}] fetch failed. Using previous nodes.")

    # 3. Smart comparison
    def get_hashable_state(servers_dict):
        state = {}
        for provider, proxies in servers_dict.items():
            cleaned_proxies = []
            for p in proxies:
                p_copy = p.copy()
                p_copy.pop('name', None)
                servername = p_copy.get('servername')
                if servername and isinstance(servername, str):
                    parts = servername.split('.')
                    if len(parts) > 2 and not all(part.isdigit() for part in parts):
                        p_copy['servername'] = '.'.join(parts[1:])
                if 'reality-opts' in p_copy and isinstance(p_copy['reality-opts'], dict):
                    opts_copy = p_copy['reality-opts'].copy()
                    opts_copy.pop('short-id', None)
                    p_copy['reality-opts'] = opts_copy
                cleaned_proxies.append(json.dumps(p_copy, sort_keys=True))
            state[provider] = sorted(cleaned_proxies)
        return state

    if not extra_servers and not existing_servers:
        return False

    if not extra_servers and existing_servers:
        # All providers switched to remote (or removed) — clear extra_servers.yaml without triggering spurious sync loops
        try:
            with open(output_file, 'w', encoding='utf-8') as f:
                yaml.dump({}, f, default_flow_style=False, allow_unicode=True, sort_keys=False)
            return False
        except Exception as e:
            log(f"❌ Failed to clear extra_servers.yaml: {e}")
            return False

    if get_hashable_state(extra_servers) == get_hashable_state(existing_servers):
        return False

    try:
        with open(output_file, 'w', encoding='utf-8') as f:
            yaml.dump(extra_servers, f, default_flow_style=False, allow_unicode=True, sort_keys=False)
        return True
    except Exception as e:
        log(f"❌ Failed to save extra_servers.yaml: {e}")
        return False

if __name__ == "__main__":
    update_extra_servers()