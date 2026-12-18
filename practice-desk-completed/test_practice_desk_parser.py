from backend.app import main as mod

pages = [
    (1, """TAX INVOICE / DELIVERY CHALLAN
CT-205 | 02 DEC 2026 | INR | printed training specimen
SUPPLIER / BILLED FROM Legal name: Cedarline Timber Company || Document no.: CT-205 GSTIN sample: OSDEMOX0205T1ZX
BUYER / BILL TO CONSIGNEE / SHIP TO Name: Juniper Transit Name: Juniper Transit Receiving Accounts ref: BILL-CT-205
CT-001 Kiln-dried pine board / lot 07 4407 10 EA 353.00 18% 3,530.00
CT-002 Structural plywood sheet / lot 08 4412 17 EA 688.00 18% 11,696.00
""", "tesseract_ocr_rot0_conf92.0"),
    (2, """Tax and settlement summary
Net taxable value 232,099.56
IGST on taxable rows 41,777.92
Amount due as printed 273,877.48
""", "tesseract_ocr_rot0_conf92.2"),
]
def test_existing_invoice_parser_example():
    result = mod.parse_invoice(pages)
    assert result["vendor"]["value"] == "Cedarline Timber Company", result["vendor"]
    assert result["invoice_number"]["value"] == "CT-205", result["invoice_number"]
    assert result["buyer"]["value"] == "Juniper Transit", result["buyer"]
    assert len(result["line_items"]) == 2, result["line_items"]
    assert result["totals"]["amount_due"] == 273877.48, result["totals"]
