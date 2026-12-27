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


def test_purchase_amount_printed_apart_serves():
    """SYNTHETIC note fact."""
    r = _capex(_filing((PPE, 'Purchases of property and equipment, net of proceeds from sales', 700)),
               {('PaymentsToAcquireProductiveAssets', 4): 1000})
    assert r['status'] == 'mapped' and r['value'] == 1000 and '[NOTE]' in r['nodes']
