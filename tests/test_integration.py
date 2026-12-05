import unittest
from unittest.mock import patch
import httpx
import server as c

def snapshot(page, more, ids, count=3):
    root={"compName":"global_cart","fields":{}}
    pg={"compName":"app_cart_pagination_container","hasMore":more,"strategy":"append","fields":{"currentPage":page,"totalCount":2}}
    blocks={"root":root,"pg":pg,"head":{"compName":"app_cart_head_component","fields":{"count":count}}}
    for i in ids:
        blocks["i"+str(i)]={"compName":"app_cart_product_component_group_x","fields":{"itemView":{"cartId":str(i),"itemId":"1005001","skuId":str(i),"title":"Test","valid":True},"quantityView":{"current":1},"priceViews":[{"amount":{"cent":199,"currencyCode":"EUR"}}],"shopView":{"name":"Test shop","sellerId":123}}}
    return {"data":blocks,"page":{"root":"root","structure":{"root":list(blocks)}},"asyncHandler":{"triggers":[]},"config":{}}
class Tests(unittest.TestCase):
    def test_eur(self):
        for v,w in [("1,99 €",1.99),("1.234,56 €",1234.56),("€3.20",3.2),("USD 1.99",None)]: self.assertEqual(c.parse_eur_price(v),w)
    def test_search_json(self):
        import json
        a={"productId":"1005001","title":{"displayTitle":"Test"},"prices":{"salePrice":{"minPrice":1.99,"currencyCode":"EUR"}},"evaluation":{"starRating":4.5},"sellingPoints":[{"tagContent":{"tagText":"Free shipping"}}]}
        row=c.public_cards('"itemList": {"content": '+json.dumps([a])+'}')[0]
        self.assertEqual(row["price"],1.99);self.assertEqual(row["tags"],["Free shipping"])
        a["prices"]["salePrice"]["currencyCode"]="USD"
        self.assertIsNone(c.public_cards('"itemList":{"content":'+json.dumps([a])+'}')[0]["price"])
    def test_all_pages(self):
        with patch.object(c,"load_cookies",return_value={"fake":"only"}),patch.object(c,"wire",side_effect=[snapshot(1,True,[1,2]),snapshot(2,False,[2,3])]) as w,patch.object(c.time,"sleep"):
            r=c.view_cart();self.assertTrue(r["complete"]);self.assertEqual(r["returned_items"],3);self.assertEqual(r["pages_fetched"],2);self.assertEqual(r["items"][0]["unit_price"]["amount"],1.99)
            self.assertEqual(w.call_args.kwargs["method"],"POST")
    def test_partial(self):
        with patch.object(c,"load_cookies",return_value={"fake":"only"}),patch.object(c,"wire",return_value=snapshot(1,True,[1,2])):
            r=c.view_cart(1);self.assertFalse(r["complete"]);self.assertEqual(r["reason"],"page_limit")
    def test_count_mismatch(self):
        with patch.object(c,"load_cookies",return_value={"fake":"only"}),patch.object(c,"wire",return_value=snapshot(1,False,[1,2])):
            self.assertFalse(c.view_cart()["complete"])
    def test_expired_items(self):
        a=snapshot(1,False,[1,2])
        a["data"]["expired"]={"compName":"app_cart_expired_product_component_group_x","fields":{"cartId":"3","itemId":"1005002","itemTitle":"Expired","status":"INVALID"}}
        with patch.object(c,"load_cookies",return_value={"fake":"only"}),patch.object(c,"wire",return_value=a):
            r=c.view_cart();self.assertTrue(r["complete"]);self.assertEqual(r["unavailable_items"],1);self.assertIsNone(r["items"][-1]["unit_price"])
    def test_count_changes(self):
        with patch.object(c,"load_cookies",return_value={"fake":"only"}),patch.object(c,"wire",side_effect=[snapshot(1,True,[1,2],4),snapshot(2,False,[3],3)]),patch.object(c.time,"sleep"):
            self.assertEqual(c.view_cart()["reason"],"cart_changed_during_read")
    def test_guard(self):
        import json
        a=snapshot(1,True,[1]);p=c.next_payload(a,"pg",a["data"]["pg"])
        url="https://acs.aliexpress.com/h5/"+c.APPEND+"/1.0/"
        c.check_request(httpx.Request("POST",url,data={"data":json.dumps(p)}))
        p["nextPage"]=False
        with self.assertRaises(RuntimeError):c.check_request(httpx.Request("POST",url,data={"data":json.dumps(p)}))
        with self.assertRaises(RuntimeError):c.check_request(httpx.Request("POST","https://acs.aliexpress.com/h5/mtop.aliexpress.trade.cart.render/1.0/",data={"data":"{}"}))
        a["data"]["pg"]["fields"]["operationType"]="delete"
        with self.assertRaises(c.ReadFailure):c.next_payload(a,"pg",a["data"]["pg"])
    def test_anonymous(self):
        seen=[]
        def handler(req):
            seen.append(req.headers.get("cookie",""))
            if len(seen)==1:return httpx.Response(200,json={"ret":["FAIL_SYS_TOKEN_EMPTY"]},headers={"set-cookie":"_m_h5_tk=fake_999; Path=/"})
            return httpx.Response(200,json={"ret":["SUCCESS"],"data":{"result":{}}})
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            jar={"aep_usuc_f":c.REGION}
            c.wire(c.PDP[0],{"productId":"1005001"},jar,c.PUBLIC,client=client)
            self.assertEqual(len(seen),2);self.assertIn("_m_h5_tk=fake_999",seen[1]);self.assertNotIn("xman",seen[1])
    def test_captcha_stops(self):
        calls=[]
        def handler(req):
            calls.append(1);return httpx.Response(200,json={"ret":["FAIL_SYS_USER_VALIDATE"],"data":{"url":"https://example.com"}})
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaisesRegex(c.ReadFailure,"interactive_validation_required"):c.wire(c.PDP[0],{}, {},c.PUBLIC,client=client)
        self.assertEqual(len(calls),1)
class QuoteTests(unittest.TestCase):
    def pdp(self,quantity=1,display="EUR",selected="123"):
        item="1005001"; sku="123"
        return {"SKU":{"selectedSkuIdStr":selected,"skuPaths":[{"skuIdStr":sku,"skuAttr":"1:2#Red","salable":True,"skuStock":5}]},
          "PRICE":{"productId":item,"region":"ES","targetSkuPriceInfo":{"salePriceString":"2,99€","sellerByLot":False},"skuIdStrPriceInfoMap":{sku:{"salePriceString":"2,99€","sellerByLot":False}}},
          "QUANTITY_PC":{"currentSkuQuantityView":{"currentCount":quantity},"allSkuQuantityView":{sku:{"maxBuyCount":5}}},
          "SHIPPING":{"originalLayoutResultList":[{"bizData":{"itemId":item,"shipToCode":"ES","displayCurrency":display,"currency":"USD","displayAmount":1.99,"formattedAmount":"1,99€","quantity":quantity,"deliveryOptionCode":"test"}}]},
          "PRICE_EXTEND":{"taxInfo":{"content":"El precio incluye el IVA | Los aranceles se calculan al finalizar la compra"}}}
    def test_quantity_and_currency(self):
        r=c.quote_from_pdp(self.pdp(),"1005001","123",1,"ES","authenticated")
        self.assertEqual(r["known_total"]["amount"],4.98);self.assertTrue(r["vat_included"]);self.assertIsNone(r["customs_duty"]);self.assertFalse(r["price_verified_at_checkout"])
        r=c.quote_from_pdp(self.pdp(3),"1005001","123",1,"ES","authenticated")
        self.assertIsNone(r["known_total"]);self.assertIsNone(r["shipping"]);self.assertEqual(r["quantity_observed"],3)
        r=c.quote_from_pdp(self.pdp(display="USD"),"1005001","123",1,"ES","public")
        self.assertIsNone(r["shipping"])
    def test_sku_and_lot(self):
        d=self.pdp(selected="999");r=c.quote_from_pdp(d,"1005001","123",1,"ES","public");self.assertIsNone(r["displayed_sku_price"]);self.assertIsNone(r["known_total"])
        d=self.pdp();d["PRICE"]["targetSkuPriceInfo"]["sellerByLot"]=True
        self.assertIsNone(c.quote_from_pdp(d,"1005001","123",1,"ES","public")["item_subtotal"])
    def test_public_isolation(self):
        with patch.object(c,"load_cookies") as account,patch.object(c,"anonymous_pdp",return_value={"result":{**self.pdp(),"PRODUCT_TITLE":{"text":"Test"}}}):
            r=c.get_purchase_quote("1005001","123",pricing_mode="public");account.assert_not_called();self.assertEqual(r["pricing_mode"],"public")
    def test_no_authenticated_fallback(self):
        with patch.object(c,"load_cookies",return_value={"fake":"only"}),patch.object(c,"wire",side_effect=c.ReadFailure("interactive_validation_required")),patch.object(c,"anonymous_pdp") as anon:
            self.assertEqual(c.get_purchase_quote("1005001","123",pricing_mode="authenticated")["status"],"interactive_validation_required");anon.assert_not_called()
    def test_missing_auth(self):
        with patch.object(c,"load_cookies",return_value={}),patch.object(c,"anonymous_pdp") as anon:
            self.assertEqual(c.get_purchase_quote("1005001","123",pricing_mode="authenticated")["status"],"authentication_required");anon.assert_not_called()
    def test_checkout_guard(self):
        import json
        url="https://acs.aliexpress.com/h5/"+c.CHECKOUT+"/1.0/"
        payload=c.checkout_payload(["123"])
        c.check_request(httpx.Request("POST",url,data={"data":json.dumps(payload)}))
        for bad in ({**payload,"pay":True},{**payload,"shippingAddressId":"123"},{**payload,"buyParams":json.dumps({"orderFrom":"BUY_NOW","items":[{"cartId":"123"}]})},c.checkout_payload(["123","123"])):
            with self.assertRaises(RuntimeError):c.check_request(httpx.Request("POST",url,data={"data":json.dumps(bad)}))
        with self.assertRaises(RuntimeError):c.check_request(httpx.Request("POST","https://acs.aliexpress.com/h5/mtop.aliexpress.checkout.createOrder/1.0/",data={"data":json.dumps(payload)}))
    def expected(self):
        return {"123":{"item_id":"1005001","sku_id":"456","quantity":1,"available":True}}
    def checkout_response(self):
        return {"data":{"pc_checkout_product_x":{"fields":{"cartId":"123","itemId":"1005001","skuId":"456","quantity":1,"valid":True}},"checkout_order_summary_TOTAL_SUMMARY":{"fields":{"summaryLines":[{"type":"PRICE","content":{"content":"2,99€"}},{"type":"DUTY_TAX_FEE","content":{"content":"3,63€"}},{"type":"DISCOUNTS","content":{"content":"-0,50€"}}]}},"checkout_order_total_x":{"fields":{"preOrderTotal":{"cent":612,"currencyCode":"EUR"}}}}}
    def test_checkout_parse(self):
        r=c.parse_checkout(self.checkout_response(),self.expected());self.assertEqual(r["checkout_total"]["amount"],6.12);self.assertEqual(r["import_charges"]["amount"],3.63);self.assertIsNone(r["shipping"]);self.assertTrue(r["price_verified_at_checkout"])
    def test_checkout_mismatch(self):
        d=self.checkout_response();d["data"]["pc_checkout_product_x"]["fields"]["quantity"]=2
        r=c.parse_checkout(d,self.expected());self.assertFalse(r["price_verified_at_checkout"]);self.assertIsNone(r["checkout_total"])
    def test_checkout_currency(self):
        d=self.checkout_response();d["data"]["checkout_order_total_x"]["fields"]["preOrderTotal"]["currencyCode"]="USD"
        self.assertIsNone(c.parse_checkout(d,self.expected())["checkout_total"])
    def test_checkout_only_existing(self):
        cart={"complete":True,"items":[{"cart_id":"123","selected":True,**self.expected()["123"]}]}
        self.assertEqual(list(c.checkout_existing(cart,None)),["123"])
        for ids in (["999"],["123","123"]):
            with self.assertRaises(c.ReadFailure):c.checkout_existing(cart,ids)
        with self.assertRaises(c.ReadFailure):c.checkout_existing({**cart,"complete":False},["123"])
    def test_incremental(self):
        cart={"complete":True,"items":[{"cart_id":i,"selected":True,**self.expected()["123"]} for i in ("123","456")]}
        with patch.object(c,"view_cart",return_value=cart),patch.object(c.time,"sleep"),patch.object(c,"render_existing",side_effect=[{"price_verified_at_checkout":True,"checkout_total":{"amount":8.21}},{"price_verified_at_checkout":True,"checkout_total":{"amount":5.11}}]):
            r=c.get_incremental_cart_cost(["123"]);self.assertEqual(r["incremental_cost"]["amount"],3.1)
    def test_postal_not_simulated(self):
        with patch.object(c,"scoped_pdp") as f:
            self.assertEqual(c.get_purchase_quote("1005001","123",postal_code="03001")["status"],"postal_code_not_supported");f.assert_not_called()
    def test_incremental_cart_changed(self):
        base={"complete":True,"items":[{"cart_id":i,"selected":True,**self.expected()["123"]} for i in ("123","456")]}
        after={"complete":True,"items":[{**x,"quantity":2} for x in base["items"]]}
        with patch.object(c,"view_cart",side_effect=[base,after]),patch.object(c.time,"sleep"),patch.object(c,"render_existing",side_effect=[{"price_verified_at_checkout":True,"checkout_total":{"amount":8.21}},{"price_verified_at_checkout":True,"checkout_total":{"amount":5.11}}]):
            r=c.get_incremental_cart_cost(["123"]);self.assertIsNone(r["incremental_cost"]);self.assertEqual(r["reason"],"cart_changed_during_comparison")
if __name__=="__main__":unittest.main(verbosity=2)

