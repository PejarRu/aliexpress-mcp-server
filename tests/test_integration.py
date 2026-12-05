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
if __name__=="__main__":unittest.main(verbosity=2)

