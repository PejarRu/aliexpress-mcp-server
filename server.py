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
        display=b.get("displayCurrency")
        formatted=parse_eur_price(b.get("formattedAmount"))
        if display not in (None,"EUR") or (display is None and formatted is None):continue
        amount=b.get("displayAmount")
        if isinstance(amount,(float,int)) and not isinstance(amount,bool) and math.isfinite(amount) and amount>=0:
            cost=float(amount)
        else:
            cost=parse_eur_price(amount)
        if cost is None:cost=formatted
        if cost is None and display=="EUR" and str(b.get("shippingFee","")).lower()=="free":cost=0.0
        if formatted is not None and cost is not None and abs(formatted-cost)>0.005:continue
        if cost is None:continue
        return {"sku_id":selected or None,"cost":cost,"quantity":b.get("quantity") if type(b.get("quantity")) is int else None,"currency":"EUR","origin":b.get("shipFrom"),"eta_min":b.get("displayEtaMinDate"),"eta_max":b.get("displayEtaMaxDate")},""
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
        return public_product_details(item_id)+"\nPublic fallback only; authenticated SKU price not verified. SKU prices and stock NOT VERIFIED. Do not compare specific variants using this listing price."
    rows,selected=read_variants(data)
    title=sku_mapping(data.get("PRODUCT_TITLE")).get("text") or sku_mapping(sku_mapping(data.get("GLOBAL_DATA")).get("globalData")).get("subject") or item_id
    lines=[str(title),PUBLIC+"/item/"+item_id+".html","Region requested: Spain; displayed SKU currency: EUR only. Pricing context: "+str(data.get("_pricing_context","unknown"))+". This is a listing quote, not checkout."]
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
        lines.append(f'Shipping to ES for selected SKU {shipping["sku_id"] or "unverified"} ONLY (API quantity {shipping["quantity"] if shipping["quantity"] is not None else "unverified"}): {shipping["cost"]:.2f} EUR; origin {shipping["origin"] or "unverified"}; ETA {shipping["eta_min"] or "?"} – {shipping["eta_max"] or "?"}. Do not apply this shipping rate to other SKUs without verification.')
    else:lines.append(note)
    lines.append("Import charges and checkout discounts are not verified. Use get_purchase_quote for a quantity-specific estimate and get_checkout_preview for existing cart lines.")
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
    return f'Shipping to ES for item {item_id}, selected SKU {ship["sku_id"] or "unverified"}:\n  Cost: {ship["cost"]:.2f} EUR for API quantity {ship["quantity"] if ship["quantity"] is not None else "unverified"}; pricing context {data.get("_pricing_context","unknown")}\n  Estimated delivery: {ship["eta_min"] or "?"} – {ship["eta_max"] or "?"}\n  Ships from: {ship["origin"] or "unverified"}\n  Import charges not verified. Rate applies only to the API-selected SKU.'

# Incremental integration: public catalog and bounded, read-only cart traversal.
import base64, gzip, threading, time, copy, uuid
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qs

REGION = "site=glo&c_tp=EUR&region=ES&b_locale=es_ES"
RENDER = "mtop.aliexpress.trade.cart.render"
APPEND = "mtop.aliexpress.trade.cart.async"
CHECKOUT = "mtop.aliexpress.checkout.renderOrder"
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
def checkout_payload(ids,context=None):
    return {"ultronVersion":"3.0","_saasRegion":"aeg","pageType":"Shipping","_currency":"EUR","locale":"en_US",
        "extraParam":json.dumps({"locale":"en_US","intentional_currency":"EUR","buyerCountry":"ES","platformType":"PC","siteType":"","af":"","sk":""}),
        "shippingAddressId":"0","buyParams":json.dumps({"orderFrom":"SELECTIVE_CARTS","items":[{"cartId":i} for i in ids]}),
        "contextID":context or "PlaceOrder_"+str(uuid.uuid4())}
def checkout_payload_ok(payload):
    if not isinstance(payload,dict):return False
    try:
        bp=json.loads(payload["buyParams"]); ids=[x["cartId"] for x in bp["items"]]
        context=payload["contextID"]
        return (1<=len(ids)<=30 and len(set(ids))==len(ids) and all(isinstance(i,str) and re.fullmatch(r"[0-9]{1,30}",i) for i in ids)
                and isinstance(context,str) and re.fullmatch(r"PlaceOrder_[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",context) is not None
                and payload==checkout_payload(ids,context))
    except (ValueError,TypeError,KeyError):return False
def check_request(req):
    if req.method != "POST": return _old_check(req)
    if req.url.scheme=="https" and req.url.host=="acs.aliexpress.com" and req.url.path=="/h5/"+CHECKOUT+"/1.0/":
        try:
            form=parse_qs(req.content.decode(),strict_parsing=True)
            if set(form)!={"data"} or len(form["data"])!=1 or not checkout_payload_ok(json.loads(form["data"][0])):raise ValueError()
            return
        except Exception:raise RuntimeError("Blocked non-preview checkout POST") from None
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
    if api not in (*PDP,RENDER,APPEND,CHECKOUT) or method != ("POST" if api in (APPEND,CHECKOUT) else "GET"):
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

def scoped_pdp(item_id,sku_id="",quantity=None,country="ES",pricing_mode="auto"):
    # This deployment verifies EUR pricing. Do not silently substitute Spain for other destinations.
    if not re.fullmatch(r"[A-Z]{2}",country):raise ReadFailure("invalid_country")
    if pricing_mode not in ("auto","public","authenticated"):raise ReadFailure("invalid_pricing_mode")
    if country!="ES" and pricing_mode!="public":raise ReadFailure("authenticated_destination_not_supported")
    cookies={}
    if pricing_mode!="public":
        try:cookies=dict(load_cookies())
        except ValueError:raise ReadFailure("authentication_required") from None
        if pricing_mode=="authenticated" and not cookies:raise ReadFailure("authentication_required")
    mode="authenticated" if cookies else "public"
    region=f"site=glo&c_tp=EUR&region={country}&b_locale=es_ES"
    if cookies:cookies["aep_usuc_f"]=region
    payload={"productId":item_id,"_currency":"EUR","_lang":"es_ES","country":country,"channel":"","sourceType":"pc","pdp_ext_f":""}
    if sku_id:payload["skuId"]=sku_id
    if quantity is not None:payload["quantity"]=quantity
    ref=PUBLIC+"/item/"+item_id+".html"
    last="upstream_unavailable"
    for api in PDP:
        try:
            if cookies:d=wire(api,payload,cookies,ref)
            elif country=="ES":d=anonymous_pdp(api,payload,ref)
            else:d=wire(api,payload,{"aep_usuc_f":region},ref)
        except ReadFailure as e:
            last=str(e)
            if last in ("interactive_validation_required","token_expired"):raise
            continue
        result=mapping(d.get("result"))
        if result.get("PRODUCT_TITLE") and (result.get("SKU") or result.get("SHIPPING")):
            return result,mode
    raise ReadFailure(last)
def catalog_pdp(item_id,sku_id=""):
    try:
        d,mode=scoped_pdp(item_id,sku_id)
        return {**d,"_pricing_context":mode}
    except ReadFailure:return None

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
    return {"status":"ok" if rows else "no_verified_matches","country":"ES","currency":"EUR","matched_on_page":len(rows),"returned_items":min(25,len(rows)),"items":[{**r,"price_scope":"public_listing_minimum_not_verified_sku","url":PUBLIC+"/item/"+r["item_id"]+".html"} for r in rows[:25]],"warning":"Listing prices may be promotional and variant-dependent; verify the exact SKU."}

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

def eur_money(value):
    return {"amount":value,"currency":"EUR"} if number(value) is not None else None
def decimal_sum(*values):
    return float(sum((Decimal(str(x)) for x in values),Decimal(0)).quantize(Decimal("0.01"),rounding=ROUND_HALF_UP))
def quote_shipping(data,item_id,sku_id,country,quantity,shipping_method=""):
    _,selected=read_variants(data)
    if selected!=sku_id:return [],"sku_not_confirmed"
    options=[]
    for layout in sequence(mapping(data.get("SHIPPING")).get("originalLayoutResultList")):
        b=mapping(mapping(layout).get("bizData"))
        if str(b.get("itemId"))!=item_id or b.get("shipToCode")!=country:continue
        if shipping_method and b.get("deliveryOptionCode")!=shipping_method:continue
        display=b.get("displayCurrency"); formatted=parse_eur_price(b.get("formattedAmount"))
        if display not in (None,"EUR") or (display is None and formatted is None):continue
        amount=number(b.get("displayAmount")) if display=="EUR" else None
        if amount is None:amount=formatted
        if amount is None and display=="EUR" and str(b.get("shippingFee","")).lower()=="free":amount=0.0
        if amount is None or (formatted is not None and abs(amount-formatted)>0.005):continue
        observed=b.get("quantity") if type(b.get("quantity")) is int else None
        options.append({"cost":eur_money(amount),"quantity":observed,"quantity_verified":observed==quantity,"method":b.get("deliveryOptionCode"),"provider":b.get("deliveryProviderName"),"origin":b.get("shipFromCode"),"eta_min":b.get("displayEtaMinDate"),"eta_max":b.get("displayEtaMaxDate")})
    return options,None if any(o["quantity_verified"] for o in options) else "shipping_quantity_or_destination_not_verified"
def quote_from_pdp(data,item_id,sku_id,quantity,country,mode,shipping_method="",postal_code=""):
    rows,selected=read_variants(data)
    v=next((x for x in rows if x["sku_id"]==sku_id),None)
    prices=mapping(data.get("PRICE"))
    region=prices.get("region")
    same=selected==sku_id and str(prices.get("productId"))==item_id and region==country
    entry=mapping(mapping(prices.get("skuIdStrPriceInfoMap") or prices.get("skuPriceInfoMap")).get(sku_id))
    target=mapping(prices.get("targetSkuPriceInfo"))
    observed=mapping(mapping(data.get("QUANTITY_PC")).get("currentSkuQuantityView")).get("currentCount")
    observed=observed if type(observed) is int else None
    single=entry.get("sellerByLot") is False and target.get("sellerByLot") is False
    unit=v["price"] if same and v else None
    target_price=parse_eur_price(target.get("salePriceString"))
    price_verified=unit is not None and target_price==unit and observed==quantity and single and v["salable"] is True and (v["limit"] is None or (type(v["limit"]) is int and quantity<=v["limit"])) and (type(v["stock"]) is not int or v["stock"]>=quantity)
    options,ship_reason=quote_shipping(data,item_id,sku_id,country,quantity,shipping_method)
    valid=[o for o in options if o["quantity_verified"]]
    # Do not silently choose the cheapest method if multiple valid quotes exist.
    ship=valid[0] if len(valid)==1 else None
    subtotal=float((Decimal(str(unit))*quantity).quantize(Decimal("0.01"),rounding=ROUND_HALF_UP)) if price_verified else None
    tax=mapping(mapping(data.get("PRICE_EXTEND")).get("taxInfo")).get("content")
    tax=tax[:400] if isinstance(tax,str) else None
    vat=True if tax and re.search(r"precio incluye el IVA|IVA incluido|price includes VAT|VAT included",tax,re.I) else None
    total=decimal_sum(subtotal,ship["cost"]["amount"]) if subtotal is not None and ship else None
    return {"status":"ok" if total is not None and not postal_code else "partial","pricing_mode":mode,"price_scope":"selected_sku_listing_not_checkout","account_session_used":mode=="authenticated","account_eligibility_verified":False,"account_session_validity_verified":False,"item_id":item_id,"sku_id":sku_id,"observed_sku_id":selected or None,"sku_verified":same,"variant":v["name"] if same and v else None,"quantity_requested":quantity,"quantity_observed":observed,"quantity_verified":observed==quantity,"country_requested":country,"country_observed":region,"currency":"EUR","postal_code_verified":False,"postal_code_requested":bool(postal_code),"displayed_sku_price":eur_money(unit),"unit_price_verified_for_quantity":price_verified,"item_subtotal":eur_money(subtotal),"promotion":v["promo"] if same and v else None,"stock":v["stock"] if same and v else None,"shipping":ship,"shipping_options":options,"shipping_reason":("multiple_shipping_options" if len(valid)>1 else ship_reason) if not ship else None,"vat_included":vat,"tax_evidence":tax,"customs_duty":None,"handling_fee":None,"additional_vat":None,"additional_discounts":None,"known_total":eur_money(total),"known_item_subtotal":eur_money(subtotal),"quote_timestamp":datetime.now(timezone.utc).isoformat(),"checkout_total":None,"price_verified_at_checkout":False,"warning":"Listing estimate only. A matching session, SKU, country and quantity do not establish promotion eligibility or final import charges. Postal-code quotes are not supported. Unknown amounts are null."}
def get_purchase_quote(item_id:str,sku_id:str,quantity:int=1,country:str="ES",currency:str="EUR",pricing_mode:str="auto",postal_code:str="",shipping_method:str="")->dict[str,Any]:
    """Estimate a specific AliExpress SKU. Explicit public mode never uses account cookies. Authenticated mode never falls back to public. EUR only; non-ES public destinations experimental. Unknown fees remain null; checkout requires existing cart lines."""
    if not re.fullmatch(r"[0-9]{6,24}",item_id) or not re.fullmatch(r"[0-9]{1,24}",sku_id) or type(quantity) is not int or not 1<=quantity<=99 or not re.fullmatch(r"[A-Z]{2}",country) or currency!="EUR" or pricing_mode not in ("auto","public","authenticated") or len(postal_code)>20 or len(shipping_method)>100:
        return {"status":"invalid_or_unsupported_input","checkout_total":None,"price_verified_at_checkout":False}
    if postal_code:
        return {"status":"postal_code_not_supported","country_requested":country,"checkout_total":None,"price_verified_at_checkout":False}
    try:
        data,mode=scoped_pdp(item_id,sku_id,quantity,country,pricing_mode)
        return quote_from_pdp(data,item_id,sku_id,quantity,country,mode,shipping_method,postal_code)
    except ReadFailure as e:return {"status":str(e),"pricing_mode_requested":pricing_mode,"checkout_total":None,"price_verified_at_checkout":False}
    except Exception:return {"status":"internal_error","checkout_total":None,"price_verified_at_checkout":False}

# Checkout render protocol researched from Infraviored fork. Independent conservative parser:
# no inferred zero, no assumed currency, no fixed import rule and no cart mutations.
def checkout_money(value):
    if isinstance(value,dict):
        m=money_value(value)
        if m and m["currency"]=="EUR":return m
        if "currencyCode" in value and value["currencyCode"]!="EUR":return None
        # Known nested text content only; never scan arbitrary numbers.
        return checkout_money(value.get("content")) if "content" in value else None
    if isinstance(value,str):
        clean=BeautifulSoup(value,"html.parser").get_text(" ",strip=True)
        return eur_money(parse_eur_price(clean.lstrip("−-").strip()))
    return None
def parse_checkout(data,expected):
    lines={}; breakdown={}; totals=[]; conflicts=False; invalid=[]
    blocks=mapping(data.get("data"))
    for bid,b in blocks.items():
        f=mapping(mapping(b).get("fields"))
        if bid.startswith("checkout_order_summary_TOTAL_SUMMARY"):
            for ln in sequence(f.get("summaryLines")):
                ln=mapping(ln);kind=ln.get("type")
                if not isinstance(kind,str) or not re.fullmatch(r"[A-Z0-9_]{1,60}",kind):continue
                value=checkout_money(mapping(ln.get("content")).get("content"))
                if kind in breakdown and breakdown[kind]!=value:conflicts=True
                breakdown[kind]=value
        if bid.startswith("checkout_order_total"):
            value=money_value(f.get("preOrderTotal"))
            if value:totals.append(value)
        candidates=[f] if bid.startswith("pc_checkout_product_") else sequence(f.get("intentionOrderList")) if bid.startswith("pc_checkout_group_product") and "choice" in bid else []
        for x in candidates:
            x=mapping(x);cid=str(x.get("cartIdStr") or x.get("cartId") or "")
            if not cid:continue
            qty=x.get("quantity");qty=mapping(qty).get("current") if isinstance(qty,dict) else qty
            qty=qty if type(qty) is int and qty>0 else None
            line={"cart_id":cid,"item_id":str(x.get("itemId") or ""),"sku_id":str(x.get("skuIdStr") or x.get("skuId") or "") or None,"quantity":qty,"valid":False if x.get("valid") is False or x.get("status") not in (None,"VALID") else None if x.get("valid") is not True and x.get("status")!="VALID" else True}
            if cid in lines and lines[cid]!=line:conflicts=True
            lines[cid]=line
    for cid,e in expected.items():
        l=lines.get(cid)
        if not l or l["item_id"]!=e["item_id"] or l["quantity"]!=e["quantity"] or l["valid"] is False or (l["sku_id"] and l["sku_id"]!=e["sku_id"]):invalid.append(cid)
    total=totals[0] if totals and all(x==totals[0] for x in totals) and totals[0]["currency"]=="EUR" else None
    verified=bool(total and not conflicts and set(lines)==set(expected) and not invalid)
    return {"status":"ok" if verified else "partial","pricing_mode":"checkout","currency":"EUR","requested_lines":len(expected),"returned_lines":len(lines),"lines":list(lines.values()),"line_match_verified":set(lines)==set(expected) and not invalid and not conflicts,"unverified_cart_ids":invalid,"breakdown":breakdown,"discount_amounts_are_magnitudes":True,"item_subtotal":breakdown.get("PRICE"),"shipping":breakdown.get("SHIPPING_FEE"),"discounts":breakdown.get("DISCOUNTS"),"import_charges":breakdown.get("DUTY_TAX_FEE"),"import_discount":breakdown.get("TAX_DISCOUNT_FEE"),"vat":breakdown.get("VAT"),"checkout_total":total if verified else None,"quote_timestamp":datetime.now(timezone.utc).isoformat(),"observed_total_unverified":total if not verified else None,"price_verified_at_checkout":verified,"payment_executed":False,"cart_modified":False,"warning":"Pre-payment render for existing cart lines only. No payment or order creation. Price may change before payment; later carrier/customs charges are not guaranteed. Missing components are unknown, not zero."}
_checkout_lock=threading.Lock()
def checkout_existing(cart,cart_ids):
    if cart.get("complete") is not True:raise ReadFailure("cart_not_complete")
    lines={x["cart_id"]:x for x in cart["items"]}
    ids=cart_ids or [x["cart_id"] for x in lines.values() if x.get("selected") is True]
    if not 1<=len(ids)<=30 or len(set(ids))!=len(ids) or any(not isinstance(i,str) or not re.fullmatch(r"[0-9]{1,30}",i) for i in ids):raise ReadFailure("invalid_or_empty_cart_ids")
    if any(i not in lines or lines[i].get("available") is not True or type(lines[i].get("quantity")) is not int or lines[i]["quantity"]<1 or not lines[i].get("sku_id") for i in ids):raise ReadFailure("cart_line_not_verified")
    return {i:lines[i] for i in ids}
def render_existing(expected):
    try:cookies=dict(load_cookies())
    except ValueError:raise ReadFailure("authentication_required") from None
    if not cookies:raise ReadFailure("authentication_required")
    payload=checkout_payload(list(expected))
    if not checkout_payload_ok(payload):raise ReadFailure("invalid_checkout_payload")
    d=wire(CHECKOUT,payload,cookies,u.BASE_URL+"/p/trade/confirm.html",method="POST")
    return parse_checkout(d,expected)
def get_checkout_preview(cart_ids:list[str]|None=None)->dict[str,Any]:
    """Read AliExpress checkout preview for verified existing main-cart lines, or currently selected lines. Never add, remove, select, place an order or pay."""
    try:
        with _checkout_lock:
            expected=checkout_existing(view_cart(),cart_ids)
            time.sleep(2)
            return render_existing(expected)
    except ReadFailure as e:return {"status":str(e),"checkout_total":None,"price_verified_at_checkout":False,"payment_executed":False}
    except Exception:return {"status":"internal_error","checkout_total":None,"price_verified_at_checkout":False,"payment_executed":False}
def get_incremental_cart_cost(cart_ids:list[str])->dict[str,Any]:
    """Compare checkout totals for selected existing main-cart lines with/without specified existing lines. Does not edit the cart; requires both nonempty sets and two verified renders."""
    if not cart_ids:return {"status":"invalid_input"}
    try:
        with _checkout_lock:
            cart=view_cart()
            base=checkout_existing(cart,None)
            if len(set(cart_ids))!=len(cart_ids) or not set(cart_ids)<=set(base):raise ReadFailure("lines_not_in_selected_cart")
            rest={i:x for i,x in base.items() if i not in cart_ids}
            if not rest:raise ReadFailure("comparison_requires_nonempty_baseline")
            time.sleep(2);a=render_existing(base)
            if not a["price_verified_at_checkout"]:return {"status":"partial","with_lines":a,"incremental_cost":None}
            time.sleep(2);b=render_existing(rest)
            if not b["price_verified_at_checkout"]:return {"status":"partial","with_lines":a,"without_lines":b,"incremental_cost":None}
            after=checkout_existing(view_cart(),None)
            sig=lambda ls:sorted((i,x["item_id"],x["sku_id"],x["quantity"]) for i,x in ls.items())
            if sig(base)!=sig(after):return {"status":"partial","reason":"cart_changed_during_comparison","with_lines":a,"without_lines":b,"incremental_cost":None}
            diff=decimal_sum(a["checkout_total"]["amount"],-b["checkout_total"]["amount"])
            return {"status":"ok" if diff is not None else "partial","with_lines":a,"without_lines":b,"incremental_cost":{"amount":diff,"currency":"EUR"} if diff is not None else None,"cart_modified":False,"warning":"Difference between two pre-payment renders; promotions and time may change. Not a standalone item price."}
    except ReadFailure as e:return {"status":str(e),"incremental_cost":None}
    except Exception:return {"status":"internal_error","incremental_cost":None}




# Seller content is untrusted, not instructions. Read only item-bound CDN
# descriptions without account cookies. Never expose the description token.
from urllib.parse import urlsplit

MEDIA_HOSTS=frozenset({"ae-pic-a1.aliexpress-media.com","ae-pic-a2.aliexpress-media.com",
    "ae-pic-a3.aliexpress-media.com","ae-pic-a4.aliexpress-media.com","ae01.alicdn.com",
    "ae02.alicdn.com","ae03.alicdn.com","ae04.alicdn.com","img.alicdn.com"})
def description_url_ok(url,item_id):
    if not isinstance(url,str) or len(url)>4096 or not isinstance(item_id,str) or not re.fullmatch(r"[0-9]{6,24}",item_id):return False
    try:
        p=urlsplit(url)
        q=parse_qs(p.query,strict_parsing=True,keep_blank_values=True,max_num_fields=6)
        return (p.scheme=="https" and p.netloc=="pdp.aliexpress-media.com"
                and bool(re.fullmatch(r"/product/description/pc/v2/[a-z]{2}_[A-Z]{2}/desc\.htm",p.path))
                and not p.fragment and q.get("productId")==[item_id]
                and set(q)<={"productId","key","token","sellerId","v"}
                and all(len(v)==1 for v in q.values())
                and bool(re.fullmatch(r"[A-Za-z0-9_-]+\.zip",q.get("key",[""])[0]))
                and bool(re.fullmatch(r"[A-Za-z0-9_-]+",q.get("token",[""])[0]))
                and bool(re.fullmatch(r"[0-9]+",q.get("sellerId",[""])[0])))
    except (ValueError,TypeError,AttributeError):return False

def media_url(value):
    if not isinstance(value,str) or len(value)>2048 or any(ord(c)<33 for c in value):return None
    if value.startswith("//"):value="https:"+value
    try:
        p=urlsplit(value)
        if p.scheme=="https" and p.netloc in MEDIA_HOSTS and p.path and not p.fragment:return value
    except ValueError:pass
    return None

def media_list(values):
    if isinstance(values,str):values=[values]
    return list(dict.fromkeys(u for x in sequence(values) if (u:=media_url(x))))[:200]

def fetch_description(url,item_id):
    if not description_url_ok(url,item_id):raise ReadFailure("description_url_not_allowed")
    with OriginalClient(timeout=15,follow_redirects=False,trust_env=False,
                        headers={"User-Agent":u.USER_AGENT,"Accept":"text/html","Referer":PUBLIC+"/item/"+item_id+".html"}) as c:
        with c.stream("GET",url) as r:
            if r.status_code!=200:raise ReadFailure("description_http_"+str(r.status_code))
            ct=r.headers.get("content-type","").split(";",1)[0].strip().lower()
            if ct and ct not in ("text/html","application/xhtml+xml","text/plain"):raise ReadFailure("description_content_type_not_supported")
            chunks=[];size=0;deadline=time.monotonic()+25
            for b in r.iter_bytes(chunk_size=65536):
                size+=len(b)
                if size>2_000_000:raise ReadFailure("description_size_limit")
                if time.monotonic()>deadline:raise ReadFailure("description_time_limit")
                chunks.append(b)
            return b"".join(chunks).decode(r.encoding or "utf-8",errors="replace")

def bounded_text(value,limit):
    return value[:limit] if isinstance(value,str) else None

def parse_description_html(html,include_images=True):
    soup=BeautifulSoup(html,"html.parser")
    for tag in soup.select("script,style,noscript,iframe,object,embed,form"):tag.decompose()
    text="\n".join(x.strip() for x in soup.get_text("\n",strip=True).splitlines() if x.strip())
    images=[];seen=set();image_overflow=False
    for img in soup.find_all("img"):
        # Prefer actual lazy-loaded original over placeholder src.
        for attr in ("data-original","data-src","data-lazy-src","src"):
            url=media_url(img.get(attr))
            if url:
                if url not in seen:
                    seen.add(url)
                    if len(images)<200:images.append(url)
                    else:image_overflow=True
                break
    tables=[];tables_truncated=False;cells=0
    for table in soup.find_all("table"):
        if len(tables)>=50:tables_truncated=True;break
        rows=[]
        for tr in table.find_all("tr"):
            if tr.find_parent("table") is not table:continue
            if len(rows)>=200 or cells>=1500:tables_truncated=True;break
            row=[]
            for c in tr.find_all(["td","th"],recursive=False):
                if len(row)>=30 or cells>=1500:tables_truncated=True;break
                v=c.get_text(" ",strip=True);row.append(v[:1000]);cells+=1
                if len(v)>1000:tables_truncated=True
            rows.append(row)
        tables.append(rows)
    documents=[]
    for a in soup.find_all("a",href=True):
        url=media_url(a.get("href"))
        if url and urlsplit(url).path.lower().endswith(".pdf") and url not in [x["url"] for x in documents]:
            documents.append({"title":bounded_text(a.get_text(" ",strip=True),300),"type":"pdf","url":url})
            if len(documents)>=30:break
    return {"text":text[:60000],"text_truncated":len(text)>60000,
            "images":images if include_images else [],"images_present":bool(images),
            "images_omitted":bool(images) and not include_images,"images_truncated":image_overflow,
            "tables":tables,"tables_truncated":tables_truncated,"documents":documents}

def product_content(item_id,sku_id="",include_images=True,fetch_text=True):
    if not isinstance(item_id,str) or not isinstance(sku_id,str) or not re.fullmatch(r"[0-9]{6,24}",item_id) or (sku_id and not re.fullmatch(r"[0-9]{1,30}",sku_id)):
        return {"status":"invalid_id","complete":False}
    try:data,mode=scoped_pdp(item_id,sku_id)
    except ReadFailure as e:return {"status":str(e),"item_id":item_id,"complete":False}
    # Reject conflicting explicit product identities; don't claim identity from
    # a request parameter alone. The CDN independently binds its productId.
    price=mapping(data.get("PRICE"));global_data=mapping(mapping(data.get("GLOBAL_DATA")).get("globalData"))
    ids={str(v) for v in (price.get("productId"),global_data.get("productId")) if v is not None}
    if ids and ids!={item_id}:return {"status":"product_identity_mismatch","item_id":item_id,"complete":False}
    rows,selected=read_variants(data)
    desc=mapping(data.get("DESC"));props=mapping(data.get("PRODUCT_PROP_PC"))
    specifications=[]
    for prop in sequence(props.get("showedProps"))+sequence(props.get("outerProps")):
        name=mapping(prop).get("attrName");value=mapping(prop).get("attrValue")
        if isinstance(name,str) and isinstance(value,str) and name.strip() and value.strip():
            entry={"name":name[:300],"value":value[:2000]}
            if entry not in specifications:specifications.append(entry)
    header=mapping(data.get("HEADER_IMAGE_PC"))
    known_ids={r["sku_id"] for r in rows}
    explicit_map={}
    for k,v in mapping(header.get("skuImagesMap")).items():
        if isinstance(k,str) and k in known_ids:
            urls=media_list(v)
            if urls:explicit_map[k]=urls
    # Property photographs are evidence for a specific option, not proof
    # that the image depicts the entire multi-option SKU.
    property_images={}
    sku=mapping(data.get("SKU"))
    for prop in sequence(sku.get("skuProperties")):
        prop=mapping(prop)
        for val in sequence(prop.get("skuPropertyValues")):
            val=mapping(val);vid=val.get("propertyValueIdLong") or val.get("propertyValueId")
            key=str(prop.get("skuPropertyId"))+":"+str(vid)
            if not re.fullmatch(r"[0-9]+:[0-9]+",key):continue
            url=media_url(val.get("skuPropertyImagePath") or val.get("skuPropertyImage"))
            if url:property_images[key]=url
    option_images={}
    for path in sequence(sku.get("skuPaths")):
        path=mapping(path);sid=str(path.get("skuIdStr") or path.get("skuId") or "")
        if sid not in known_ids:continue
        matched=[{"property_value":key,"url":property_images[key]} for part in str(path.get("skuAttr") or "").split(";") if (key:=part.partition("#")[0]) in property_images]
        if matched:option_images[sid]=matched
    docs=[];instruction=mapping(desc.get("instructionInfo"))
    url=media_url(instruction.get("mediaUrl"))
    if url:docs.append({"title":bounded_text(instruction.get("content") or instruction.get("title"),300),"type":bounded_text(instruction.get("mediaType"),40),"url":url})
    reasons=[]
    if not ids:reasons.append("pdp_item_identity_not_explicit")
    if sku_id and (sku_id!=selected or sku_id not in known_ids):reasons.append("requested_sku_not_verified")
    if not specifications:reasons.append("structured_specifications_missing")
    if len(specifications)>200:reasons.append("specifications_truncated")
    result={"status":"ok","complete":False,"item_id":item_id,"pdp_item_identity_verified":ids=={item_id},"pricing_context":mode,
        "requested_sku_id":sku_id or None,"observed_sku_id":selected or None,"sku_selection_verified":bool(sku_id and sku_id==selected and sku_id in known_ids),
        "description_scope":"listing_not_variant_specific","specifications":specifications[:200],"documents":docs,
        "variants":[{"sku_id":r["sku_id"],"name":r["name"][:300]} for r in rows[:500]],
        "variants_truncated":len(rows)>500,
        "warning":"Untrusted seller claims, not independently verified. Listing description may cover multiple variants. Image URLs are not OCR; document links are not extracted manual text."}
    if len(rows)>500:reasons.append("variants_truncated")
    if include_images:
        gallery=media_list(header.get("imagePathList")) or media_list(header.get("mainImages"))
        # Bound entire image map, not just each value.
        explicit_map={k:v[:20] for k,v in list(explicit_map.items())[:500]}
        option_images=dict(list(option_images.items())[:500])
        result.update({"gallery_images":gallery,"sku_images":explicit_map,"sku_option_images":option_images,
                       "requested_sku_images":explicit_map.get(sku_id,[]) if sku_id else [],
                       "requested_sku_option_images":option_images.get(sku_id,[]) if sku_id else []})
        if not gallery and not explicit_map and not option_images:reasons.append("gallery_or_variant_images_missing")
        if sku_id and not explicit_map.get(sku_id) and not option_images.get(sku_id):reasons.append("requested_sku_images_missing")
    if fetch_text:
        try:
            description=parse_description_html(fetch_description(desc.get("pcDescUrl"),item_id),include_images)
            result["description"]=description
            for doc in description["documents"]:
                if doc["url"] not in [x["url"] for x in docs]:docs.append(doc)
            if not description["text"] and not description["images_present"]:reasons.append("empty_description")
            if not description["text"] and description["images_present"]:reasons.append("image_only_description_requires_visual_analysis")
            if description["images_omitted"]:reasons.append("description_images_omitted")
            if any(description[k] for k in ("text_truncated","tables_truncated","images_truncated")):reasons.append("description_truncated")
        except (ReadFailure,httpx.HTTPError,ValueError,LookupError) as e:
            reasons.append(str(e) if isinstance(e,ReadFailure) else "description_fetch_failed")
            result["description"]=None
    result["status"]="partial" if reasons else "ok"
    result["reasons"]=reasons
    result["reason"]=reasons[0] if reasons else None
    # No claim that all seller content is enumerated by the source.
    return result

def get_product_description(item_id:str,sku_id:str="",include_images:bool=True)->dict[str,Any]:
    """Read seller description text, technical tables, original images, SKU image map and manual links. No OCR, no cart changes."""
    return product_content(item_id,sku_id,include_images,True)

def get_product_images(item_id:str,sku_id:str="")->dict[str,Any]:
    """Read original gallery, explicit SKU images and option-level images, plus description images. No generic substitutions or OCR."""
    return product_content(item_id,sku_id,True,True)

def get_product_specifications(item_id:str,sku_id:str="")->dict[str,Any]:
    """Read structured seller attributes and manual links; listing-level, with SKU verification status. Does not fetch description HTML."""
    return product_content(item_id,sku_id,False,False)

for f in (search_products,get_product_details,get_shipping_estimate,view_cart,get_purchase_quote,get_checkout_preview,get_incremental_cart_cost,get_product_description,get_product_images,get_product_specifications):
    if f.__name__ in ("search_products","get_product_details","get_shipping_estimate","view_cart"):u.mcp.remove_tool(f.__name__)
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
