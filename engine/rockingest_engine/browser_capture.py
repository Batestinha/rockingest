"""Bounded public browser capture. No cookies, credentials or downloads survive."""
from __future__ import annotations

import json
import os
import tempfile
import time
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from . import blobs, capture
from .db import canonical


class NoVisibleTable(Exception):
    """The page's tables never become visible (tabbed menus, price lists): there is nothing to paginate."""


def capture_document(url, original, *, timeout=150):
    from playwright.sync_api import sync_playwright
    deadline=time.monotonic()+timeout
    states, tables, pdfs, totals = [], [], [], []
    with tempfile.TemporaryDirectory(prefix='website-browser-') as scratch, sync_playwright() as runtime:
        browser=runtime.chromium.launch(executable_path='/usr/bin/chromium', headless=True,
            args=['--no-sandbox','--disable-dev-shm-usage','--disable-crash-reporter'], downloads_path=scratch,
            env={'PATH':os.environ.get('PATH','/usr/bin:/bin'),'LANG':'C.UTF-8',
                 'XDG_CONFIG_HOME':scratch,'XDG_CACHE_HOME':scratch,'TMPDIR':scratch})
        try:
            context=browser.new_context(accept_downloads=False, service_workers='block',
                viewport={'width':1440,'height':1000})
            page=context.new_page()
            page.set_default_timeout(20000)
            checked=set()
            def request(route):
                target=route.request.url
                if not target.startswith(('http://','https://')):
                    route.abort(); return
                if capture.pdf_url(target) or route.request.resource_type in ('media','font') or (
                    route.request.is_navigation_request() and route.request.frame!=page.main_frame):
                    if capture.pdf_url(target): pdfs.append(target)
                    route.abort(); return
                host=urlsplit(target).netloc
                if host not in checked:
                    try: capture.public_url(target)
                    except Exception: route.abort(); return
                    checked.add(host)
                route.continue_()
            context.route('**/*', request)
            # Stop PDF/attachment bodies at response headers, including opaque
            # URLs. Browser capture has the same consent boundary as HTTP capture.
            cdp=context.new_cdp_session(page)
            cdp.send('Fetch.enable',{'patterns':[{'urlPattern':'*','requestStage':'Response'}]})
            def response_headers(event):
                headers={h['name'].lower():h['value'].lower() for h in event.get('responseHeaders',[])}
                media=headers.get('content-type','').split(';')[0]
                blocked=media in ('application/pdf','application/octet-stream') or 'attachment' in headers.get('content-disposition','')
                try:
                    if blocked:
                        pdfs.append(event['request']['url'])
                        cdp.send('Fetch.failRequest',{'requestId':event['requestId'],'errorReason':'BlockedByClient'})
                    else:
                        cdp.send('Fetch.continueResponse',{'requestId':event['requestId']})
                except Exception:
                    if not page.is_closed():raise
            cdp.on('Fetch.requestPaused', response_headers)
            def response(r):
                if '/cloud-data/' not in r.url or not r.ok:
                    return
                try:
                    value=r.json()
                    if isinstance(value,dict) and value.get('dataItems'):
                        meta=value.get('pagingMetadata',{})
                        totals.append({'url':urlsplit(r.url)._replace(query='').geturl(),
                                       'blob':blobs.put(canonical(value)),
                                       'count':meta.get('count'),'total':meta.get('total')})
                except Exception:
                    pass  # DOM pagination still has to close and reconcile.
            page.on('response', response)
            page.goto(url,wait_until='domcontentloaded',timeout=40000)
            try:
                page.locator('table:visible').first.wait_for(timeout=20000)
            except Exception as error:
                # 9.8 Gravity's home page holds 43 tables, all hidden: waiting for one to show failed every hour.
                if not page.is_closed() and page.locator('table:visible').count() == 0:
                    raise NoVisibleTable() from error
                raise
            # Hydrated component counts, not network-idle (analytics can stream).
            page.locator('table').first.scroll_into_view_if_needed()
            page.wait_for_timeout(1500)
            for ti in range(page.locator('table').count()):
                table=page.locator('table').nth(ti)
                container=table.locator('xpath=ancestor::*[.//button[@data-testid="page-next" or @aria-label="Next" or @aria-label="Próximo" or @aria-label="Próxima" or @aria-label="Seguinte"]][1]')
                if not container.count():
                    container=table.locator('xpath=..')
                next_button=container.locator('button[data-testid="page-next"],button[aria-label="Next"],button[aria-label="Próximo"],button[aria-label="Próxima"],button[aria-label="Seguinte"]')
                # Wait for the lazy dataset; a temporarily disabled Next is not
                # a terminal pagination receipt.
                if next_button.count():
                    for _ in range(60):
                        visible=table.locator('tbody tr').count()
                        if next_button.first.is_enabled() or totals and max(t.get('total') or 0 for t in totals)<=visible: break
                        page.wait_for_timeout(250)
                rows, signatures, counter_total=[],set(),None
                for index in range(200):
                    if time.monotonic()>deadline: raise capture.CaptureError('browser_capture_deadline')
                    markup=table.evaluate('(t)=>t.outerHTML')
                    snapshot=blobs.put(markup.encode())
                    parsed=BeautifulSoup(markup,'html.parser')
                    current=parsed.select('tbody tr') or [r for r in parsed.select('tr') if r.select('td')]
                    signature=canonical([str(r) for r in current])
                    if signature in signatures: raise capture.CaptureError('browser_pagination_repeated')
                    signatures.add(signature)
                    for ri,row in enumerate(current):
                        row['data-capture-state-sha']=snapshot
                        row['data-capture-row']=str(ri)
                        rows.append(str(row))
                    states.append({'table':ti,'page':index+1,'blob':snapshot,'rows':len(current)})
                    import re
                    label=container.inner_text()
                    match=re.search(r'(?:Page|Página)\s+(\d+)\s+(?:of|de)\s+(\d+)',label,re.I)
                    if match: counter_total=int(match.group(2))
                    enabled=bool(next_button.count() and next_button.first.is_enabled())
                    if not enabled:
                        if counter_total and index+1!=counter_total: raise capture.CaptureError('browser_pagination_incomplete')
                        break
                    before=table.inner_text()
                    next_button.first.click()
                    page.wait_for_function('(x)=>document.querySelectorAll("table")[x.i].innerText!==x.before',
                                           arg={'i':ti,'before':before}, timeout=20000)
                    page.wait_for_timeout(200)
                else: raise capture.CaptureError('browser_pagination_limit')
                tables.append({'index':ti,'rows':rows,'pages':len(signatures),'declaredPages':counter_total})
            # Keep the original DOM's complete gallery, not only currently mounted
            # browser slides. Replace only the table rows that were enumerated.
            combined=BeautifulSoup(original,'html.parser')
            for table,result in zip(combined.select('table'),tables):
                body=table.find('tbody')
                if body is None:
                    body=combined.new_tag('tbody');table.append(body)
                    for row in list(table.find_all('tr',recursive=False)):
                        if row.select('td'): row.decompose()
                body.clear()
                for row in BeautifulSoup(''.join(result['rows']),'html.parser').select('tr'): body.append(row)
            counts=[{'index':t['index'],'rows':len(t['rows']),'pages':t['pages'],'declaredPages':t['declaredPages']} for t in tables]
            if len(tables)==1 and totals:
                expected=max((t.get('total') or 0) for t in totals)
                if expected and expected!=counts[0]['rows']:
                    error=capture.CaptureError('browser_dataset_count_mismatch')
                    error.details={'tables':counts,'datasets':[{'count':t.get('count'),'total':t.get('total')} for t in totals]}
                    raise error
                counts[0]['declaredRows']=expected or None
            return str(combined).encode(), {'required':True,'complete':True,'tables':counts,'states':states,'datasets':totals}, list(dict.fromkeys(pdfs))
        finally:
            cdp.remove_listener('Fetch.requestPaused',response_headers)
            browser.close()
