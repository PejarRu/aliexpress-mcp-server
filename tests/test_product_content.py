import unittest
from unittest.mock import patch
import server as s

class ProductContentTests(unittest.TestCase):
    def test_description_guard(self):
        item="1005013212238656"
        url="https://pdp.aliexpress-media.com/product/description/pc/v2/es_ES/desc.htm?productId="+item+"&key=abc.zip&token=def&sellerId=1"
        self.assertTrue(s.description_url_ok(url,item))
        self.assertFalse(s.description_url_ok(url,"999999"))
        self.assertFalse(s.description_url_ok(url.replace("pdp.aliexpress-media.com","evil.example"),item))
        self.assertFalse(s.description_url_ok(url+"&productId="+item,item))
        self.assertFalse(s.description_url_ok(url.replace("https:","http:"),item))
    def test_html(self):
        r=s.parse_description_html('<script>secret</script><p>PD 20V 5A</p><img src="//ae-pic-a1.aliexpress-media.com/kf/a.jpg"><img src="https://evil.example/x"><table><tr><td>USB-C</td><td>100 W</td></tr></table>')
        self.assertIn("20V 5A",r["text"])
        self.assertNotIn("secret",r["text"])
        self.assertEqual(r["images"],["https://ae-pic-a1.aliexpress-media.com/kf/a.jpg"])
        self.assertEqual(r["tables"],[[["USB-C","100 W"]]])
    def test_variant_and_partial(self):
        d={"SKU":{"selectedSkuIdStr":"123","skuPaths":[{"skuIdStr":"123","skuAttr":"14:1"}]},"PRICE":{"productId":"1005001"},"DESC":{},"PRODUCT_PROP_PC":{"showedProps":[{"attrName":"Power","attrValue":"100W"}]},"HEADER_IMAGE_PC":{"skuImagesMap":{"123":["https://ae-pic-a1.aliexpress-media.com/kf/a.jpg"]}}}
        with patch.object(s,"scoped_pdp",return_value=(d,"authenticated")),patch.object(s,"fetch_description",side_effect=s.ReadFailure("description_url_not_allowed")):
            r=s.get_product_description("1005001","123")
            self.assertEqual(r["status"],"partial")
            self.assertTrue(r["sku_selection_verified"])
            self.assertEqual(r["specifications"][0]["value"],"100W")
            self.assertEqual(len(r["requested_sku_images"]),1)
            self.assertFalse(s.get_product_description("1005001","456")["sku_selection_verified"])

    def test_partial_missing_content(self):
        with patch.object(s,"scoped_pdp",return_value=({"PRICE":{"productId":"1005001"}},"public")):
            r=s.get_product_specifications("1005001")
            self.assertEqual(r["status"],"partial")
            self.assertIn("structured_specifications_missing",r["reasons"])
    def test_item_mismatch(self):
        with patch.object(s,"scoped_pdp",return_value=({"PRICE":{"productId":"1005002"}},"public")):
            self.assertEqual(s.get_product_description("1005001")["status"],"product_identity_mismatch")
    def test_lazy_image_and_pdf(self):
        r=s.parse_description_html('<img src="https://ae01.alicdn.com/kf/placeholder.jpg" data-src="//ae01.alicdn.com/kf/full.jpg"><a href="//ae01.alicdn.com/kf/manual.pdf">Manual</a>',False)
        self.assertTrue(r["images_present"]);self.assertTrue(r["images_omitted"]);self.assertEqual(r["images"],[])
        self.assertEqual(r["documents"][0]["type"],"pdf")
    def test_option_images_distinct_from_sku(self):
        d={"PRICE":{"productId":"1005001"},"SKU":{"selectedSkuIdStr":"123","skuPaths":[{"skuIdStr":"123","skuAttr":"14:1#Red"}],"skuProperties":[{"skuPropertyId":14,"skuPropertyValues":[{"propertyValueId":1,"skuPropertyImagePath":"//ae01.alicdn.com/kf/red.jpg"}]}]}}
        with patch.object(s,"scoped_pdp",return_value=(d,"public")),patch.object(s,"fetch_description",return_value="<p>Seller claim</p>"):
            r=s.get_product_images("1005001","123")
            self.assertTrue(r["sku_selection_verified"])
            self.assertEqual(r["requested_sku_images"],[])
            self.assertEqual(r["requested_sku_option_images"][0]["property_value"],"14:1")
    def test_description_transport_no_cookies(self):
        import httpx
        original=s.OriginalClient;requests=[]
        def response(req):
            requests.append(req)
            return httpx.Response(200,headers={"content-type":"text/html"},text="<p>100 W</p>")
        url="https://pdp.aliexpress-media.com/product/description/pc/v2/es_ES/desc.htm?productId=1005001&key=a.zip&token=b&sellerId=1"
        with patch.object(s,"OriginalClient",side_effect=lambda **kw:original(transport=httpx.MockTransport(response),**kw)):
            self.assertIn("100 W",s.fetch_description(url,"1005001"))
        self.assertEqual(len(requests),1);self.assertNotIn("cookie",requests[0].headers)
    def test_description_redirect_stops(self):
        import httpx
        original=s.OriginalClient;requests=[]
        def response(req):
            requests.append(req);return httpx.Response(302,headers={"location":"https://evil.example/"})
        url="https://pdp.aliexpress-media.com/product/description/pc/v2/es_ES/desc.htm?productId=1005001&key=a.zip&token=b&sellerId=1"
        with patch.object(s,"OriginalClient",side_effect=lambda **kw:original(transport=httpx.MockTransport(response),**kw)):
            with self.assertRaises(s.ReadFailure):s.fetch_description(url,"1005001")
        self.assertEqual(len(requests),1)
    def test_table_bounds(self):
        r=s.parse_description_html("<table>"+"<tr><td>test</td></tr>"*205+"</table>")
        self.assertEqual(len(r["tables"][0]),200);self.assertTrue(r["tables_truncated"])
    def test_challenge_no_description_request(self):
        with patch.object(s,"scoped_pdp",side_effect=s.ReadFailure("interactive_validation_required")),patch.object(s,"fetch_description") as f:
            self.assertEqual(s.get_product_description("1005001")["status"],"interactive_validation_required")
            f.assert_not_called()
