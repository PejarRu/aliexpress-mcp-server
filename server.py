import os, re, json, hmac, logging
from pathlib import Path
import httpx
import uvicorn
from starlette.responses import JSONResponse
import upstream as u

# All outbound requests must be GET to known AliExpress read endpoints.
OriginalClient = httpx.Client
allowed_apis = {"mtop.aliexpress.pdp.pc.query", "mtop.aliexpress.itemdetail.pc.asyncPCDetail", "mtop.aliexpress.itemdetail.msite", "mtop.aliexpress.trade.cart.render"}
def check_request(req):
    host, path = req.url.host, req.url.path
    ok = req.method == "GET" and req.url.scheme == "https"
    if host in {"www.aliexpress.com", "es.aliexpress.com"}:
        ok = ok and bool(re.fullmatch(r"/(?:w/wholesale-[^/]+|item/[0-9]+)\.html", path))
    elif host == "acs.aliexpress.com":
        ok = ok and any(path == "/h5/" + api + "/1.0/" for api in allowed_apis)
    else:
        ok = False
    if not ok:
        raise RuntimeError("Outbound request blocked by read-only allowlist")

class RestrictedClient(OriginalClient):
    def __init__(self, *args, **kwargs):
        kwargs["follow_redirects"] = False
        kwargs["trust_env"] = False
        kwargs["event_hooks"] = {"request": [check_request]}
        super().__init__(*args, **kwargs)
u.httpx.Client = RestrictedClient

token = os.getenv("MCP_API_TOKEN", "")
def load_cookies():
    path = Path(os.getenv("ALIEXPRESS_CREDENTIALS", "/credentials/aliexpress.json"))
    if not path.is_file():
        return {}
    if len(token) < 32:
        raise ValueError("Account disabled until a private MCP API token is configured.")
    try:
        data = json.loads(path.read_text())
        cookies = data.get("cookies", {})
        if not isinstance(cookies, dict) or not all(isinstance(k, str) and isinstance(v, str) for k,v in cookies.items()):
            raise ValueError("Invalid cookie format")
        return cookies
    except Exception:
        raise ValueError("Invalid or unreadable account session file") from None
u.load_cookies = load_cookies
u.AUTH_EXPIRED_MSG = "AliExpress account session not configured or expired. Authorize the account privately; do not share cookies in chat."
u.COUNTRY = "ES"
u.CURRENCY = "EUR"
def parse_price(text):
    if not text:
        return None
    m = re.search(r"(?:[€$]|EUR|USD|CAD)?\s*(\d+(?:[.,]\d{3})*(?:[.,]\d{1,2})?)", str(text))
    if not m:
        return None
    x = m.group(1)
    if "," in x and "." in x:
        x = x.replace(".", "").replace(",", ".") if x.rfind(",") > x.rfind(".") else x.replace(",", "")
    elif "," in x:
        x = x.replace(",", ".") if len(x.rsplit(",",1)[1]) <= 2 else x.replace(",", "")
    try:
        return float(x)
    except ValueError:
        return None
u.parse_price = parse_price
# Public catalog fallback, never sends account session.
from urllib.parse import quote
from bs4 import BeautifulSoup
import math
PUBLIC="https://es.aliexpress.com"
def public_get(path,params=None):
    with OriginalClient(timeout=12,follow_redirects=True,max_redirects=4,trust_env=False,event_hooks={"request":[check_request]},headers={"User-Agent":u.USER_AGENT,"Accept-Language":"es-ES,es;q=0.9"}) as c:
        r=c.get(PUBLIC+path,params=params);r.raise_for_status()
        return r.text
def euro(s):
    if not s:return None
    s=str(s).replace("\u00a0"," ").replace("\u202f"," ")
    m=re.search(r"(?:€|EUR)\s*(\d+(?:[.,]\d{3})*(?:[.,]\d{1,2})?)|(\d+(?:[.,]\d{3})*(?:[.,]\d{1,2})?)\s*(?:€|EUR)",s,re.I)
    if not m:return None
    x=m.group(1) or m.group(2)
    if "," in x and "." in x:x=x.replace(".","").replace(",",".") if x.rfind(",")>x.rfind(".") else x.replace(",","")
    elif "," in x:x=x.replace(",",".") if len(x.rsplit(",",1)[1])<=2 else x.replace(",","")
    try:
        v=float(x);return v if math.isfinite(v) and v>=0 else None
    except ValueError:return None
def public_cards(html):
    rows=[];seen=set()
    for a in BeautifulSoup(html,"html.parser").select("a.search-card-item"):
        m=re.search(r"/item/(\d+)\.html",a.get("href",""))
        title=a.select_one("[class*='--titleText--']")
        if not m or not title or m[1] in seen:continue
        p=a.select_one("[class*='--price-sale--']")
        rating=a.select_one("[class*='--starRating--']")
        trade=a.select_one("[class*='--trade--']")
        v=None
        if rating:
            try:
                v=float(rating.get_text(strip=True).replace(",","."))
                if not 0<=v<=5:v=None
            except ValueError:pass
        seen.add(m[1]);rows.append(dict(item_id=m[1],title=title.get_text(" ",strip=True),price=euro(p.get_text(" ",strip=True)) if p else None,rating=v,sold=trade.get_text(" ",strip=True) if trade else None))
    return rows
def find_public(query,sort_by="best_match"):
    slug=quote(query.strip().replace(" ","-"),safe="-")
    opts={"orders":"total_tranpro_desc","price_asc":"price_asc","price_desc":"price_desc"}
    return public_cards(public_get("/w/wholesale-"+slug+".html",{"SortType":opts[sort_by]} if sort_by in opts else None))
def search_products(query:str,min_rating:float=0,max_price:float=0,sort_by:str="best_match")->str:
    """Search public AliExpress Spain listings. Price filters use EUR; missing prices are not estimated."""
    try: rows=find_public(query,sort_by)
    except Exception as e:return "Public search unavailable: "+type(e).__name__
    rows=[r for r in rows if (not min_rating or r["rating"] is not None and r["rating"]>=min_rating) and (not max_price or r["price"] is not None and r["price"]<=max_price)]
    if not rows:return "No matching public listings; result may be incomplete."
    if sort_by in ("price_asc","price_desc"):rows.sort(key=lambda r:r["price"] if r["price"] is not None else (float("inf") if sort_by=="price_asc" else -1),reverse=sort_by=="price_desc")
    out=[f"{len(rows)} public listings (Spain, EUR); prices may be promotional and variant-dependent."]
    for r in rows[:25]:
        line=r["title"]+" — "+(f'{r["price"]:.2f} EUR' if r["price"] is not None else "price unavailable")
        if r["rating"] is not None:line+=f' · rating {r["rating"]}/5'
        if r["sold"]:line+=" · "+r["sold"]
        out.append(line+"\n  "+PUBLIC+"/item/"+r["item_id"]+".html")
    return "\n".join(out)
def get_product_details(item_id:str="",url:str="")->str:
    """Read public product metadata for an exact listing. Report missing fields instead of guessing; prices in EUR."""
    if not item_id and url:
        m=re.search(r"/item/(\d+)\.html",url);item_id=m[1] if m else ""
    if not re.fullmatch(r"\d{6,24}",item_id):return "Provide a numeric product ID or item URL."
    try:soup=BeautifulSoup(public_get("/item/"+item_id+".html"),"html.parser")
    except Exception as e:return "Public product page unavailable: "+type(e).__name__
    def meta(k):
        x=soup.find("meta",property=k);return x.get("content","").strip() if x else ""
    title=meta("og:title")
    if not title or title.lower() in ("aliexpress","aliexpress.com"):return "No reliable public product metadata; interactive validation may be required."
    out=[title,PUBLIC+"/item/"+item_id+".html"]
    if meta("og:image"):out.append("Image: "+meta("og:image"))
    price=None;source=""
    if meta("product:price:currency")=="EUR":
        try:price=float(meta("product:price:amount"));source="product metadata"
        except ValueError:pass
    row=None
    if price is None:
        try:
            row=next((x for x in find_public(" ".join(title.split()[:7])) if x["item_id"]==item_id),None)
            if row:price=row["price"];source="matching public search listing"
        except Exception:pass
    if price is not None:out.append(f"Public displayed price: {price:.2f} EUR ({source}; variant and promotion dependent)")
    else:out.append("Price: unavailable in public data")
    if row and row["rating"] is not None:out.append(f'Rating: {row["rating"]}/5')
    if row and row["sold"]:out.append(row["sold"])
    out.append("Seller, exact variant, shipping cost, dispatch country and ETA: not verified from public metadata.")
    return "\n".join(out)

# SKU-aware details from the existing read-only MTOP endpoint.
# Field mapping informed by upstream PR #5 and jnslmk/aliexpress-mcp.
# Region cookie is scoped to catalog requests, never persisted or used for cart.
logging.getLogger("httpx").setLevel(logging.WARNING)
def sku_mapping(v):
    return v if isinstance(v,dict) else {}

def parse_eur_price(value):
    if not isinstance(value,str):
        return None
    t=value.strip().replace("\u00a0"," ").replace("\u202f"," ")
    m=re.fullmatch(r"(?:€|EUR)\s*([0-9][0-9., ]*)|([0-9][0-9., ]*)\s*(?:€|EUR)",t,re.I)
    if not m:return None
    n=(m.group(1) or m.group(2)).strip().replace(" ","")
    if "," in n and "." in n:
        n=n.replace(".","").replace(",",".") if n.rfind(",")>n.rfind(".") else n.replace(",","")
    elif "," in n:
        n=n.replace(",",".") if len(n.rsplit(",",1)[1])<=2 else n.replace(",","")
    elif "." in n and len(n.rsplit(".",1)[1])==3:
        n=n.replace(".","")
    try:
        price=float(n)
        return price if math.isfinite(price) and price>=0 else None
    except ValueError:return None

def catalog_pdp(item_id,sku_id=""):
    cookies=dict(u.load_cookies())
    if not cookies:return None
    cookies["aep_usuc_f"]="site=glo&c_tp=EUR&region=ES&b_locale=es_ES"
    payload={"productId":item_id,"_currency":"EUR","_lang":"es_ES","country":"ES","channel":"","sourceType":"pc","pdp_ext_f":""}
    if sku_id:payload["skuId"]=sku_id
    for api in ("mtop.aliexpress.pdp.pc.query","mtop.aliexpress.itemdetail.pc.asyncPCDetail","mtop.aliexpress.itemdetail.msite"):
        try:
            r=u.mtop_call(api,"1.0",payload,cookies=cookies,referer=PUBLIC+"/item/"+item_id+".html")
            data=sku_mapping(sku_mapping(r.get("data")).get("result"))
            if any("SUCCESS" in str(x) for x in r.get("ret",[])) and data.get("PRODUCT_TITLE") and (data.get("SKU") or data.get("SHIPPING")):
                return data
        except Exception as e:
            logging.getLogger(__name__).debug("PDP request failed: %s",type(e).__name__)
    return None

def read_variants(data):
    sku=sku_mapping(data.get("SKU"))
    prices=sku_mapping(data.get("PRICE"))
    pm=sku_mapping(prices.get("skuIdStrPriceInfoMap") or prices.get("skuPriceInfoMap"))
    quantity=sku_mapping(sku_mapping(data.get("QUANTITY_PC")).get("allSkuQuantityView"))
    promos=sku_mapping(sku_mapping(data.get("PRICE_BANNER")).get("atmosphereCodeMap"))
    names={}
    for prop in sku.get("skuProperties") or []:
        if not isinstance(prop,dict):continue
        for val in prop.get("skuPropertyValues") or []:
            if not isinstance(val,dict):continue
            vid=val.get("propertyValueIdLong") or val.get("propertyValueId")
            key=f"{prop.get('skuPropertyId')}:{vid}"
            names[key]=val.get("propertyValueDisplayName") or val.get("propertyValueDefinitionName") or val.get("propertyValueName")
    rows=[];seen=set()
    for path in sku.get("skuPaths") or []:
        if not isinstance(path,dict):continue
        sid=str(path.get("skuIdStr") or path.get("skuId") or "")
        if not re.fullmatch(r"\d+",sid) or sid in seen:continue
        seen.add(sid)
        labels=[]
        for part in str(path.get("skuAttr") or "").split(";"):
            key,_,label=part.partition("#")
            if key:labels.append(str(label or names.get(key) or key))
        entry=sku_mapping(pm.get(sid))
        qty=sku_mapping(quantity.get(sid))
        promo=promos.get(sid)
        salable=path.get("salable")
        if salable not in (True,False):salable=None
        stock=path.get("skuStock")
        if isinstance(stock,int) and stock==0:salable=False
        promo=promo if isinstance(promo,str) else None
        original=sku_mapping(entry.get("originalPrice"))
        original_eur=parse_eur_price(original.get("formatedAmount") or original.get("formattedAmount"))
        rows.append({"sku_id":sid,"name":" / ".join(labels) or "Unlabeled SKU","price":parse_eur_price(entry.get("salePriceString")),"original_price":original_eur,"salable":salable,"stock":stock,"limit":qty.get("maxBuyCount"),"limit_hint":qty.get("hintText") or qty.get("maxBuyCountStr"),"promo":promo})
    selected=str(sku.get("selectedSkuIdStr") or sku.get("selectedSkuId") or prices.get("selectedSkuId") or "")
    return rows,selected

def selected_shipping(data,requested_sku=""):
    variants,selected=read_variants(data)
    if requested_sku and requested_sku!=selected:
        return None,"Requested SKU was not selected by the API; variant shipping unverified."
    for layout in sku_mapping(data.get("SHIPPING")).get("originalLayoutResultList") or []:
        b=sku_mapping(sku_mapping(layout).get("bizData"))
        if b.get("shipToCode")!="ES":continue
        amount=b.get("displayAmount")
        if isinstance(amount,(float,int)) and not isinstance(amount,bool) and math.isfinite(amount) and amount>=0:
            cost=float(amount)
        else:
            cost=parse_eur_price(amount)
        if cost is None and str(b.get("shippingFee","")).lower()=="free":cost=0.0
        if cost is None:continue
        return {"sku_id":selected or None,"cost":cost,"origin":b.get("shipFrom"),"eta_min":b.get("displayEtaMinDate"),"eta_max":b.get("displayEtaMaxDate")},""
    return None,"Shipping to ES not verified; no confirmed shipping price returned."

public_product_details=get_product_details
def get_product_details(item_id:str="",url:str="")->str:
    """Get exact listing SKU names, individual EUR prices, stock and selected-SKU shipping to Spain. Public fallback never verifies variants."""
    if not item_id and url:
        match=re.search(r"/item/(\d+)\.html",url);item_id=match[1] if match else ""
    if not re.fullmatch(r"\d{6,24}",item_id):return "Provide a numeric product ID or item URL."
    try:data=catalog_pdp(item_id)
    except Exception:data=None
    if not data:
        return public_product_details(item_id)+"\nSKU prices and stock NOT VERIFIED. Do not compare specific variants using this listing price."
    rows,selected=read_variants(data)
    title=sku_mapping(data.get("PRODUCT_TITLE")).get("text") or sku_mapping(sku_mapping(data.get("GLOBAL_DATA")).get("globalData")).get("subject") or item_id
    lines=[str(title),PUBLIC+"/item/"+item_id+".html","Region requested: Spain; displayed SKU currency: EUR only."]
    meta=u._extract_pdp_fields({"data":{"result":data}},item_id)
    if meta.get("rating") is not None:lines.append(f'Rating: {meta["rating"]}/5; reviews: {meta.get("review_count") or "unverified"}')
    if meta.get("seller_name"):lines.append(f'Seller: {meta["seller_name"]}')
    if meta.get("image_url") and str(meta["image_url"]).startswith("https://"):lines.append(f'Image: {meta["image_url"]}')
    if any(v["promo"] and any(k in v["promo"].lower() for k in ("welcome","new_user","newuser")) for v in rows):
        lines.append("Warning: some SKUs are marked as new-user/welcome promotions; regular prices are not verified.")
    if not rows:
        lines.append("SKU variants not verified. No exact variant price available.")
    else:
        lines.append(f"Variants ({len(rows)}); API prices may be promotional and may differ at checkout:")
        for v in rows:
            price=f'{v["price"]:.2f} EUR' if v["price"] is not None else "price unverified"
            line=f'- {v["name"]} | {price} | SKU {v["sku_id"]}'
            if v["salable"] is False:line+=" | SOLD OUT"
            elif v["salable"] is None:line+=" | availability unverified"
            elif v["stock"] is not None:line+=f' | stock {v["stock"]}'
            if v["original_price"] is not None:line+=f' | original {v["original_price"]:.2f} EUR'
            if v["limit"] is not None:line+=f' | max buy {v["limit"]}'
            if v["limit_hint"]:line+=f' | {v["limit_hint"]}'
            if v["promo"]:line+=f' | promo {v["promo"]}'
            if v["sku_id"]==selected:line+=" | selected by API"
            lines.append(line)
    shipping,note=selected_shipping(data)
    if shipping:
        lines.append(f'Shipping to ES for selected SKU {shipping["sku_id"] or "unverified"} ONLY: {shipping["cost"]:.2f} EUR; origin {shipping["origin"] or "unverified"}; ETA {shipping["eta_min"] or "?"} – {shipping["eta_max"] or "?"}. Do not apply this shipping rate to other SKUs without verification.')
    else:lines.append(note)
    lines.append("Import charges and checkout discounts are not verified.")
    return "\n".join(lines)

def get_shipping_estimate(item_id:str,sku_id:str="")->str:
    """Check shipping to Spain. Optional sku_id requests a specific variant; shipping is reported only if the response confirms that selection."""
    if not re.fullmatch(r"\d{6,24}",item_id) or (sku_id and not re.fullmatch(r"\d{1,24}",sku_id)):
        return "Invalid product or SKU ID."
    try:data=catalog_pdp(item_id,sku_id)
    except Exception:data=None
    if not data:return "Shipping to Spain could not be verified."
    ship,note=selected_shipping(data,sku_id)
    if not ship:return note
    return f'Shipping to ES for item {item_id}, selected SKU {ship["sku_id"] or "unverified"}:\n  Cost: {ship["cost"]:.2f} EUR\n  Estimated delivery: {ship["eta_min"] or "?"} – {ship["eta_max"] or "?"}\n  Ships from: {ship["origin"] or "unverified"}\n  Import charges not verified. Rate applies only to the API-selected SKU.'

# Incremental integration: public catalog and bounded, read-only cart traversal.
import base64, gzip, threading, time, copy
from typing import Any
from urllib.parse import parse_qs

REGION = "site=glo&c_tp=EUR&region=ES&b_locale=es_ES"
RENDER = "mtop.aliexpress.trade.cart.render"
APPEND = "mtop.aliexpress.trade.cart.async"
PDP = ("mtop.aliexpress.pdp.pc.query", "mtop.aliexpress.itemdetail.pc.asyncPCDetail", "mtop.aliexpress.itemdetail.msite")
CART_REFERER = u.BASE_URL + "/p/shoppingcart/index.html"
_lock = threading.Lock()
_anon_lock = threading.Lock()
_anon = {}
_anon_time = 0
_old_check = check_request
def mapping(v): return v if isinstance(v, dict) else {}
def sequence(v): return v if isinstance(v, list) else []
def comp(b): return str(mapping(b).get("compName") or mapping(b).get("tag") or "")
def pagination(state):
    return next(((k,b) for k,b in mapping(state.get("data")).items()
                 if comp(b) == "app_cart_pagination_container"), None)
def append_snapshot_ok(data):
    if set(data) != {"config","operator","asyncHandler","data","page"}: return False
    blocks=mapping(data["data"]); op=data["operator"]; root=mapping(data["page"]).get("root")
    if not isinstance(op,str) or not isinstance(root,str) or op == root or set(blocks) != {op,root}: return False
    p=blocks[op]; f=mapping(mapping(p).get("fields"))
    return (comp(p)=="app_cart_pagination_container" and mapping(p).get("hasMore") is True
            and mapping(p).get("strategy")=="append" and set(f)<= {"currentPage","totalCount"}
            and isinstance(f.get("currentPage"),int) and not isinstance(f["currentPage"],bool)
            and comp(blocks[root])=="global_cart")
def cart_payload():
    return {"_currency":"EUR","shipToCountry":"ES","_saasRegion":"aeg","locale":"en_US",
            "bizParams":json.dumps({"platformType":"DESKTOP","pcChoiceNewCart":1})}
def check_request(req):
    if req.method != "POST": return _old_check(req)
    if req.url.scheme != "https" or req.url.host != "acs.aliexpress.com" or req.url.path != "/h5/"+APPEND+"/1.0/":
        raise RuntimeError("Blocked non-read request")
    try:
        form=parse_qs(req.content.decode(),strict_parsing=True)
        if set(form)!={"data"} or len(form["data"])!=1: raise ValueError()
        payload=json.loads(form["data"][0])
        if set(payload)!=set(cart_payload())|{"compress","params","nextPage"}: raise ValueError()
        if any(payload[k]!=v for k,v in cart_payload().items()) or payload["compress"] is not True or payload["nextPage"] is not True: raise ValueError()
        data=json.loads(gzip.decompress(base64.b64decode(payload["params"],validate=True)))
        if not append_snapshot_ok(data): raise ValueError()
    except Exception: raise RuntimeError("Blocked non-pagination cart POST") from None

class ReadFailure(Exception): pass
def wire(api,payload,cookies,referer,method="GET",client=None):
    if api not in (*PDP,RENDER,APPEND) or (method=="POST") != (api==APPEND):
        raise ReadFailure("unsupported_request")
    for attempt in range(2):
        data=json.dumps(payload,separators=(",",":"),ensure_ascii=False)
        t=str(int(time.time()*1000)); tok=u._h5_token_prefix(cookies) or ""
        query={"jsv":"2.6.2","appKey":u.MTOP_APP_KEY,"t":t,"sign":u._mtop_sign(tok,t,u.MTOP_APP_KEY,data),
               "api":api,"v":"1.0","type":"originaljson","dataType":"json","timeout":"20000","AntiCreep":"true","AntiFlood":"true"}
        headers={"User-Agent":u.USER_AGENT,"Accept":"application/json, text/plain, */*","Accept-Language":"en-GB,en;q=0.9","Referer":referer,"Origin":u.BASE_URL,
                 "Cookie":"; ".join(k+"="+v for k,v in cookies.items())}
        kwargs={"params":query,"headers":headers}
        if method=="POST": kwargs["data"]={"data":data}
        else: query["data"]=data
        try:
            if client is None:
                with RestrictedClient(timeout=15) as c: r=c.request(method,u.MTOP_BASE+"/h5/"+api+"/1.0/",**kwargs)
            else: r=client.request(method,u.MTOP_BASE+"/h5/"+api+"/1.0/",**kwargs)
            r.raise_for_status()
            txt=r.text.strip()
            if txt.startswith("mtopjsonp") and txt.endswith(")"): txt=txt.split("(",1)[1][:-1]
            response=json.loads(txt)
        except Exception as e: raise ReadFailure("upstream_"+type(e).__name__) from None
        codes=[str(x).split("::")[0] for x in sequence(mapping(response).get("ret"))]
        if any("USER_VALIDATE" in c or "RGV587" in c or "CAPTCHA" in c.upper() for c in codes): raise ReadFailure("interactive_validation_required")
        # Update only the MTOP pair, never persist or intermingle account and anonymous tokens.
        for k in ("_m_h5_tk","_m_h5_tk_enc"):
            v=r.cookies.get(k)
            if v: cookies[k]=v
        if any(c=="SUCCESS" for c in codes): return mapping(response.get("data"))
        if attempt==0 and any("TOKEN_EMPTY" in c or "TOKEN_EXPIRED" in c or "TOKEN_EXOIRED" in c for c in codes) and u._h5_token_prefix(cookies): continue
        raise ReadFailure("token_expired" if any("TOKEN" in c for c in codes) else "upstream_rejected")
    raise ReadFailure("upstream_rejected")

def anonymous_pdp(api,payload,referer):
    global _anon_time
    with _anon_lock:
        if time.monotonic()-_anon_time>900: _anon.clear()
        cookies={"aep_usuc_f":REGION,**_anon}
        try: return wire(api,payload,cookies,referer)
        finally:
            _anon.clear(); _anon.update({k:cookies[k] for k in ("_m_h5_tk","_m_h5_tk_enc") if k in cookies}); _anon_time=time.monotonic()

def catalog_pdp(item_id,sku_id=""):
    payload={"productId":item_id,"_currency":"EUR","_lang":"es_ES","country":"ES","channel":"","sourceType":"pc","pdp_ext_f":""}
    if sku_id: payload["skuId"]=sku_id
    ref=PUBLIC+"/item/"+item_id+".html"
    # Preserve account-specific prices and shipping when authorized; anonymous fallback also works without a session.
    try: cookies=dict(load_cookies())
    except ValueError: cookies={}
    if cookies: cookies["aep_usuc_f"]=REGION
    for use_account in ([True,False] if cookies else [False]):
        for api in PDP:
            try: d=wire(api,payload,cookies,ref) if use_account else anonymous_pdp(api,payload,ref)
            except ReadFailure as e:
                if str(e)=="interactive_validation_required": return None
                continue
            result=mapping(d.get("result"))
            if result.get("PRODUCT_TITLE") and (result.get("SKU") or result.get("SHIPPING")): return result
    return None

old_public_cards=public_cards
def number(v):
    return float(v) if isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) and v>=0 else None
def public_cards(html):
    rows={}
    marker=re.compile(r'"itemList"\s*:\s*\{\s*"content"\s*:\s*')
    for match in marker.finditer(html):
        try: items,_=json.JSONDecoder().raw_decode(html,match.end())
        except ValueError: continue
        for item in sequence(items):
            it=mapping(item); pid=str(it.get("productId") or it.get("redirectedId") or "")
            title=mapping(it.get("title")).get("displayTitle") if isinstance(it.get("title"),dict) else it.get("title")
            if not re.fullmatch(r"\d{6,24}",pid) or not isinstance(title,str) or not title.strip(): continue
            p=mapping(mapping(it.get("prices")).get("salePrice")); ev=mapping(it.get("evaluation"))
            price=number(p.get("minPrice")) if p.get("currencyCode")=="EUR" else None
            if price is None and p.get("currencyCode")=="EUR": price=parse_eur_price(p.get("formattedPrice"))
            rating=number(ev.get("starRating"))
            tags=[str(x) for t in sequence(it.get("sellingPoints")) if (x:=mapping(mapping(t).get("tagContent")).get("tagText")) and not str(x).lower().startswith(("save ","ahorra "))]
            rows[pid]={"item_id":pid,"title":title.strip(),"price":price,"rating":rating if rating is not None and rating<=5 else None,"sold":mapping(it.get("trade")).get("tradeDesc"),"tags":tags,"source":"embedded_json"}
    for row in old_public_cards(html):
        if row["item_id"] not in rows: rows[row["item_id"]]={**row,"source":"html","tags":[]}
        else:
            for k in ("price","rating","sold"):
                if rows[row["item_id"]].get(k) is None: rows[row["item_id"]][k]=row.get(k)
    return list(rows.values())

def search_products(query:str,min_rating:float=0,max_price:float=0,sort_by:str="best_match")->dict[str,Any]:
    """Search public Spanish AliExpress listings. Structured EUR prices, unknowns are null. Returns at most 25 matches from the retrieved page, not all marketplace results."""
    if not query.strip() or len(query)>250 or sort_by not in ("best_match","orders","price_asc","price_desc") or not 0<=min_rating<=5 or max_price<0:
        return {"status":"invalid_input","items":[]}
    try: rows=find_public(query,sort_by)
    except Exception as e: return {"status":"upstream_unavailable","items":[],"error":type(e).__name__}
    rows=[r for r in rows if (not min_rating or r["rating"] is not None and r["rating"]>=min_rating) and (not max_price or r["price"] is not None and r["price"]<=max_price)]
    if sort_by.startswith("price_"): rows.sort(key=lambda r:r["price"] if r["price"] is not None else (float("inf") if sort_by=="price_asc" else -1),reverse=sort_by=="price_desc")
    return {"status":"ok" if rows else "no_verified_matches","country":"ES","currency":"EUR","matched_on_page":len(rows),"returned_items":min(25,len(rows)),"items":[{**r,"url":PUBLIC+"/item/"+r["item_id"]+".html"} for r in rows[:25]],"warning":"Listing prices may be promotional and variant-dependent; verify the exact SKU."}

def merge_state(old,new):
    out=copy.deepcopy(old)
    out.setdefault("data",{}).update(copy.deepcopy(mapping(new.get("data"))))
    a=mapping(out.get("asyncHandler")); b=mapping(new.get("asyncHandler"))
    out["asyncHandler"]={**a,**b,"triggers":list(a.get("triggers") or [])+[t for t in b.get("triggers") or [] if t not in (a.get("triggers") or [])]}
    structure=out.setdefault("page",{}).setdefault("structure",{})
    for k,kids in mapping(mapping(new.get("page")).get("structure")).items():
        if not isinstance(kids,list): continue
        for other,values in structure.items():
            if other!=k and isinstance(values,list): values[:]=[v for v in values if v not in kids]
        have=structure.setdefault(k,[]); have.extend(v for v in kids if v not in have)
    for k in ("global","config"):
        if new.get(k): out[k]=copy.deepcopy(new[k])
    return out

def next_payload(merged,op,block):
    root=mapping(merged.get("page")).get("root")
    data={"config":merged.get("config"),"operator":op,"asyncHandler":merged.get("asyncHandler"),"page":merged.get("page"),"data":{op:block,root:mapping(merged.get("data")).get(root)}}
    if not append_snapshot_ok(data): raise ReadFailure("unrecognized_pagination_shape")
    return {**cart_payload(),"compress":True,"nextPage":True,"params":base64.b64encode(gzip.compress(json.dumps(data,separators=(",",":"),ensure_ascii=False).encode())).decode()}

def money_value(amount):
    d=mapping(amount); cent=number(d.get("cent")); cur=d.get("currencyCode")
    return {"amount":round(cent/100,2),"currency":cur} if cent is not None and isinstance(cur,str) and re.fullmatch("[A-Z]{3}",cur) else None
def text_currency(v):
    v=str(v or "")
    if "€" in v or re.search(r"\bEUR\b",v): return "EUR"
    if "US $" in v or "US$" in v or "USD" in v: return "USD"
    return None
def parse_cart_pages(pages):
    items={}; count=None; checked_count=None; summary=None; channels=[]; counts=set()
    for state in pages:
        for b in mapping(state.get("data")).values():
            name=comp(b); f=mapping(mapping(b).get("fields"))
            if name.startswith("app_cart_head_component"):
                if type(f.get("count")) is int:
                    count=f["count"]; counts.add(count)
                for ch in sequence(mapping(f.get("businessCartInfo")).get("businessCarts")):
                    ch=mapping(ch); label=re.sub(r"<[^>]*>","",str(ch.get("subCartDesc") or ""))
                    m=re.search(r"\d+",label)
                    entry={"business":ch.get("business"),"name":ch.get("cartDesc"),"reported_count":int(m[0]) if m else None,"included":False}
                    if entry not in channels: channels.append(entry)
                if isinstance(f.get("selectNum"),int): checked_count=f["selectNum"]
            if name.startswith("app_cart_summary_component"):
                cur=f.get("payCurrencyCode"); blocks=sequence(mapping(f.get("summaryTabVO")).get("priceBlockList"))
                if blocks:
                    pb=mapping(blocks[0]); total=money_value(pb.get("total"))
                    summary={"scope":"selected_items_only","currency":cur,"total":total,"lines":[{"type":mapping(x).get("type"),"price":money_value(mapping(x).get("amount"))} for x in sequence(pb.get("summaryLines"))]}
            if name.startswith("app_cart_expired_product_component"):
                cid=f.get("cartId"); pid=f.get("itemId")
                if cid is not None and pid is not None:
                    items[str(cid)]={"cart_id":str(cid),"item_id":str(pid),"sku_id":str(f["skuId"]) if f.get("skuId") is not None else None,"title":f.get("itemTitle"),"variant":None,"quantity":None,"selected":False,"available":False,"status":f.get("status"),"invalid_reason":f.get("invalidText"),"unit_price":None,"shop":None,"shipping":None,"url":PUBLIC+"/item/"+str(pid)+".html"}
                continue
            if not name.startswith("app_cart_product_component"): continue
            iv=mapping(f.get("itemView")); q=mapping(f.get("quantityView")); shop=mapping(f.get("shopView")); log=mapping(f.get("logisticsView")); cid=iv.get("cartId")
            if cid is None or not iv.get("itemId"): continue
            prices=[p for x in sequence(f.get("priceViews")) if (p:=money_value(mapping(x).get("amount"))) is not None]
            price=prices[0] if prices else None
            try: ut=mapping(json.loads(log.get("shippingUTParams") or "{}"))
            except (TypeError,ValueError): ut={}
            raw=log.get("freightCost") or log.get("freightDisplayText")
            ship_cur=text_currency(raw); cost=parse_price(raw) if ship_cur else None
            if log.get("freeShipping") is True: cost=0; ship_cur=price.get("currency") if price else None
            items[str(cid)]={"cart_id":str(cid),"item_id":str(iv["itemId"]),"sku_id":str(iv.get("skuId")) if iv.get("skuId") is not None else None,"title":iv.get("title"),"variant":mapping(iv.get("sku")).get("skuInfo"),"quantity":q.get("current"),"selected":mapping(f.get("checkbox")).get("selected"),"available":iv.get("valid"),"status":iv.get("status"),"unit_price":price,"shop":{"name":shop.get("name"),"seller_id":str(shop["sellerId"]) if shop.get("sellerId") is not None else None},"shipping":{"amount":cost,"currency":ship_cur,"display":str(raw)[:180] if raw else None,"delivery_min":ut.get("deliveryDateMin"),"delivery_max":ut.get("deliveryDate")},"url":PUBLIC+"/item/"+str(iv["itemId"])+".html"}
    return list(items.values()),count,checked_count,summary,channels,len(counts)>1

def view_cart(max_pages:int=15)->dict[str,Any]:
    """Read the personal cart, automatically following pagination. Returns complete=false with a reason if any page is missing, never assumes partial results are the entire cart. max_pages 1–30. Prices are in the reported currency; no cart edits."""
    if not 1<=max_pages<=30: return {"status":"invalid_input","complete":False,"items":[]}
    try: cookies=dict(load_cookies())
    except ValueError: cookies={}
    if not cookies: return {"status":"authentication_required","complete":False,"items":[]}
    pages=[]; reason=None; more=None
    with _lock:
        try:
            state=wire(RENDER,{"platformType":"DESKTOP",**cart_payload()},cookies,CART_REFERER)
            pages=[state]; merged=copy.deepcopy(state); seen=set()
            while True:
                pg=pagination(state); more=pg[1].get("hasMore") if pg else None
                if more is not True: break
                if len(pages)>=max_pages: reason="page_limit"; break
                op,block=pg; page=mapping(block.get("fields")).get("currentPage")
                if not isinstance(page,int) or page in seen: reason="pagination_stalled"; break
                seen.add(page)
                payload=next_payload(merged,op,block)
                time.sleep(2)
                state=wire(APPEND,payload,cookies,CART_REFERER,method="POST")
                if not mapping(state.get("data")): reason="empty_page_response"; break
                pages.append(state); merged=merge_state(merged,state)
        except ReadFailure as e: reason=str(e)
        except Exception as e: reason="internal_"+type(e).__name__
    items,count,checked,summary,channels,count_changed=parse_cart_pages(pages)
    if count_changed: reason="cart_changed_during_read"
    complete=bool(pages) and reason is None and more is not True and count is not None and count==len(items)
    if not complete and reason is None: reason="count_mismatch_or_missing_pagination"
    return {"status":"ok" if complete else ("partial" if pages else "unavailable"),"complete":complete,"total_items":count,"returned_items":len(items),"pages_fetched":len(pages),"has_more":False if complete else (True if more is True or (count is not None and count>len(items)) else None),"reason":reason,"selected_items_reported":checked,"known_quantity_sum":sum(x["quantity"] for x in items if type(x["quantity"]) is int),"unavailable_items":sum(x["available"] is False for x in items),"separate_carts":channels,"scope":"main_cart","items":items,"summary":summary,"warning":"Summary applies only to selected items; separate business carts are not included. Do not infer a full-cart total or convert currencies silently."}



for f in (search_products,get_product_details,get_shipping_estimate,view_cart):
    u.mcp.remove_tool(f.__name__)
    u.mcp.tool(annotations={"readOnlyHint":True,"destructiveHint":False,"idempotentHint":True,"openWorldHint":True})(f)

u.mcp.settings.stateless_http = True
u.mcp.settings.json_response = True
app = u.mcp.streamable_http_app()

class PrivateApp:
    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            if scope["path"] == "/healthz":
                return await JSONResponse({"status":"ok","read_only":True})(scope,receive,send)
            if token:
                headers = dict(scope.get("headers", []))
                expected = ("Bearer " + token).encode()
                if not hmac.compare_digest(headers.get(b"authorization", b""), expected):
                    return await JSONResponse({"error":"unauthorized"},status_code=401)(scope,receive,send)
        await app(scope,receive,send)
if __name__ == "__main__":
    uvicorn.run(PrivateApp(), host="0.0.0.0",port=8080,access_log=False)
