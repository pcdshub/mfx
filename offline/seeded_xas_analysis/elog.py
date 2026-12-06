"""P4: eLog poster and ARP job counters. Dry run by default: nothing leaves the process unless
post=True is passed (the job's --post flag).

Post: one per run, tag 'seeded_xas,<step>', full monitor names, fragment path, accept hint.
Transport (ASSUMED, not exercised off shift): the LCLS logbook web service
  POST https://pswww.slac.stanford.edu/ws-kerb/lgbk/lgbk/<exp>/ws/new_elog_entry
  form fields log_text, log_tags, run_num (Kerberos via requests_kerberos / krtc),
or, when $ELOG_URL_TEMPLATE is set, that template with {exp}.
Counters: ARP's $JID_UPDATE_COUNTERS (only set inside an ARP job) gets a short key/value list;
also only with post=True.
"""
from __future__ import annotations

import json
import os
from typing import Dict, List, Optional

ELOG_URL = 'https://pswww.slac.stanford.edu/ws-kerb/lgbk/lgbk/{exp}/ws/new_elog_entry'
TAG_BASE = 'seeded_xas'


def tags_for(step: str) -> str:
    return '%s,%s' % (TAG_BASE, step) if step else TAG_BASE


def post(exp: str, text: str, step: str = '', run: Optional[int] = None, post: bool = False,
         printer=print, timeout: float = 20.0) -> Dict:
    """Post (post=True) or print (default, dry run). Never raises; returns {posted, dry_run, error}."""
    tags = tags_for(step)
    out = dict(posted=False, dry_run=not post, error=None, tags=tags)
    if not post:
        printer('[eLog DRY RUN] exp=%s run=%s tags=%s\n%s' % (exp, run, tags, text))
        return out
    url = os.environ.get('ELOG_URL_TEMPLATE', ELOG_URL).format(exp=exp)
    try:
        import requests
        auth = None
        try:
            from requests_kerberos import HTTPKerberosAuth, OPTIONAL
            auth = HTTPKerberosAuth(mutual_authentication=OPTIONAL)
        except ImportError:
            try:
                from krtc import KerberosTicket
                hdr = KerberosTicket('HTTP@pswww.slac.stanford.edu').getAuthHeaders()
            except Exception:
                hdr = {}
        data = {'log_text': text, 'log_tags': tags}
        if run is not None:
            data['run_num'] = str(int(run))
        if auth is not None:
            r = requests.post(url, data=data, auth=auth, timeout=timeout)
        else:
            r = requests.post(url, data=data, headers=hdr, timeout=timeout)
        ok = r.status_code == 200
        try:
            ok = ok and bool(r.json().get('success', True))
        except ValueError:
            pass
        out['posted'] = ok
        if not ok:
            out['error'] = 'HTTP %s: %s' % (r.status_code, r.text[:200])
    except Exception as ex:                                    # never crash the job on a post
        out['error'] = '%s: %s' % (type(ex).__name__, ex)
    if out['error']:
        printer('FAIL eLog post: %s' % out['error'])
    return out


def counters(items: List[List[str]], post: bool = False, printer=print) -> bool:
    """ARP job status counters ([[label, value], ...]); only inside ARP and only with post=True."""
    url = os.environ.get('JID_UPDATE_COUNTERS')
    if not (post and url):
        return False
    try:
        import requests
        requests.post(url, json=[{'key': k, 'value': str(v)} for k, v in items], timeout=10)
        return True
    except Exception as ex:
        printer('counters not updated: %s' % ex)
        return False


def accept_hint(name: str) -> str:
    return "x.cal_accept('%s', source='sd')" % name


def format_post(run: int, step: str, result_line: str, fragments: List[str], latency_s: Optional[float],
                lines: List[str] = (), accept: List[str] = ()) -> str:
    out = ['seeded_xas %s run %d: %s' % (step, run, result_line)]
    if latency_s is not None:
        out.append('latency (run end -> post): %.0f s' % latency_s)
    out += list(lines)
    for f in fragments:
        out.append('fragment: %s' % f)
    for a in accept:
        out.append('accept: %s' % accept_hint(a))
    return '\n'.join(out)
