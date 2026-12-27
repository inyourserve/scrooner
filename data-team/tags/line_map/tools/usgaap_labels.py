"""Builds rules/usgaap_standard_labels.csv: the us-gaap standard and terse label of every taxonomy year, for the elements
listed. total_debt's R-page caption source never counts a row title that is one of them.

Usage: python3 -I usgaap_labels.py elements.txt us-gaap-2014.zip ... > usgaap_standard_labels.csv
The zips are FASB's release archives (URLs in data-team/tags/taxonomy/README.md); elements.txt has one element per line."""
import collections
import csv
import re
import sys
import zipfile
import xml.etree.ElementTree as ET

XLINK = '{http://www.w3.org/1999/xlink}'


def labels(archive):
    """(element, label text) for the standard and terse roles of one release."""
    z = zipfile.ZipFile(archive)
    for name in z.namelist():
        if not re.search(r'/elts/us-gaap-lab-[\d-]+\.xml$', name):
            continue
        for link in ET.fromstring(z.read(name)):
            found, resources, arcs = {}, collections.defaultdict(list), []
            for el in link:
                kind = el.get(XLINK + 'type')
                if kind == 'locator':
                    found[el.get(XLINK + 'label')] = el.get(XLINK + 'href').split('#')[1]
                elif kind == 'resource':
                    resources[el.get(XLINK + 'label')].append((el.get(XLINK + 'role').rsplit('/', 1)[1], ''.join(el.itertext()).strip()))
                elif kind == 'arc':
                    arcs.append((el.get(XLINK + 'from'), el.get(XLINK + 'to')))
            for start, end in arcs:
                element = found.get(start, '')
                if element.startswith('us-gaap_'):
                    for role, text in resources.get(end, ()):
                        if role in ('label', 'terseLabel'):
                            yield element[8:], text


def main(elements, *archives):
    with open(elements) as fh:
        wanted = set(fh.read().split())
    rows = {pair for archive in archives for pair in labels(archive) if pair[0] in wanted}
    out = csv.writer(sys.stdout, lineterminator='\n')
    out.writerow(['element', 'label'])
    out.writerows(sorted(rows))


if __name__ == '__main__':
    main(*sys.argv[1:])
