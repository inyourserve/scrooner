"""X272 on the FY resolver: a line that nets property sales against purchases is never capex (NXT FY2017, filing
0001654954-19-005027, R5: 'Proceeds from sale / purchase of property & equipment, net' 3,133,532)."""
import resolve_cf

PPE = 'PaymentsToAcquirePropertyPlantAndEquipment'


def _filing(*lines):
    rows = [('NetCashProvidedByUsedInOperatingActivities', 'Net cash used in operating activities', -5464679), *lines,
            ('NetCashProvidedByUsedInInvestingActivities', 'Net cash from investing activities', 3117858)]
    return {'vals': '~'.join(f'{t}|4|{v}' for t, _, v in rows), 'calc': '',
            'lines': '~'.join(f'CF|5|{i}|{t}|0|0||{lb}|{v}' for i, (t, lb, v) in enumerate(rows, 1))}


def _capex(filing, notes=None):
    return resolve_cf.resolve_cf(filing, notes or {})['capex']


def test_net_line_holds():
    r = _capex(_filing((PPE, 'Proceeds from sale / purchase of property & equipment, net', -3133532)))
    assert r['value'] is None and r['status'] == 'combined' and r['flags'] == 'capex_net_of_disposals'


def test_separate_purchase_line_serves():
    r = _capex(_filing((PPE, 'Purchases of property and equipment', 900),
                       ('ProceedsFromSaleOfPropertyPlantAndEquipment', 'Proceeds from sale of property and equipment', 40)))
    assert r['status'] == 'mapped' and r['value'] == 900


def test_a_note_fact_without_a_caption_is_not_a_purchase_amount():
    """FSI-shaped: a note figure equal to the net line is no gross amount."""
    r = _capex(_filing((PPE, 'Sale (purchase) of property and equipment', 101762)),
               {('PaymentsToAcquireProductiveAssets', 4): 101762})
    assert r['value'] is None and r['flags'] == 'capex_net_of_disposals'


def test_an_element_label_is_not_a_printed_caption():
    """RDN 0000890926-21-000092 prints 'Purchases of property and equipment'; FSN stores the element's label."""
    r = _capex(_filing(('PaymentsForProceedsFromProductiveAssets', 'Payments for (Proceeds from) Productive Assets', 10594)))
    assert r['flags'] != 'capex_net_of_disposals'
