# What it is for: checks the return paths between orders, programmes, learners and the provider contact.
# What uses it: the web route test suite.
# What would break without it: a return link could lose its originating record or accept an unrelated one.

import re
from html import unescape


def link(page, target):
    tag = re.search(rf'<a\b[^>]*id="{target}"[^>]*>', page)
    assert tag, target
    return unescape(re.search(r'href="([^"]+)"', tag.group()).group(1))


def back(page):
    match = re.search(r'class="back-link press" href="([^"]+)"', page)
    assert match
    return unescape(match.group(1))


def test_order_programme_and_contact_return_to_their_opening_links(client, callers):
    headers = callers['A']
    orders = client.get('/orders', headers=headers).text
    order_href = unescape(re.search(r'href="(/orders/[^"?]+)"', orders).group(1))
    order = client.get(order_href, headers=headers).text
    programme_id = re.search(r'id="order-programme-([0-9a-f-]{36})"', order).group(1)
    programme_href = link(order, f'order-programme-{programme_id}')
    programme = client.get(programme_href, headers=headers).text
    assert back(programme) == f'{order_href}#order-programme-{programme_id}'
    contact = client.get(link(order, 'order-contact'), headers=headers).text
    assert back(contact) == f'{order_href}#order-contact'


def test_returns_preserve_course_order_and_learner_context_and_reject_foreign_origins(client, callers):
    headers = callers['A']
    orders = client.get('/orders', headers=headers).text
    assert back(client.get(link(orders, 'order-help-contact'), headers=headers).text) == '/orders#order-help-contact'
    order_href = unescape(re.search(r'href="(/orders/[^"?]+)"', orders).group(1))
    order = client.get(order_href + '?from=overview', headers=headers).text
    line_id = re.search(r'id="line-([0-9a-f-]{36})"', order).group(1)
    course_href = link(order, f'line-{line_id}')
    course = client.get(course_href, headers=headers).text
    assert back(client.get(link(course, 'course-contact'), headers=headers).text) == course_href + '#course-contact'
    programme_id = re.search(r'id="order-programme-([0-9a-f-]{36})"', order).group(1)
    programme_href = link(order, f'order-programme-{programme_id}')
    programme = client.get(programme_href, headers=headers).text
    assert back(programme) == order_href + '?from=overview#order-programme-' + programme_id
    learner_id = re.search(r'id="learner-([0-9a-f-]{36})"', programme).group(1)
    learner = client.get(link(programme, f'learner-{learner_id}'), headers=headers).text
    assert back(learner) == programme_href + '#learner-' + learner_id
    foreign_orders = client.get('/orders', headers=callers['B']).text
    foreign_order = unescape(re.search(r'href="/orders/([^"?]+)"', foreign_orders).group(1))
    assert back(client.get(f'/contact?from=order&order={foreign_order}', headers=headers).text) == '/'
    assert back(client.get(f'/programmes/{programme_id}?from=orders&order={foreign_order}', headers=headers).text).startswith('/reports#')


def test_paid_receipt_context_survives_contact_and_programme(client, callers):
    headers = callers['A']
    orders = client.get('/orders', headers=headers).text
    match = re.search(r'id="(paid-spend-[^"]+)" href="(/orders/[0-9a-f-]{36}\?paid_course=[^"#]+)(?:#[^"]*)?"', orders)
    assert match
    source, order_href = map(unescape, match.groups())
    orders_href = f'/orders?paid_source={source}'
    selected_orders = client.get(orders_href, headers=headers).text
    contact = client.get(link(selected_orders, 'order-help-contact'), headers=headers).text
    assert back(contact) == orders_href + '#order-help-contact'
    invalid = client.get('/contact?from=orders&paid_source=unknown', headers=headers).text
    assert back(invalid) == '/orders#order-help-contact'
    order = client.get(order_href, headers=headers).text
    assert back(client.get(link(order, 'order-contact'), headers=headers).text) == order_href + '#order-contact'
    programme_id = re.search(r'id="order-programme-([0-9a-f-]{36})"', order).group(1)
    programme = client.get(link(order, f'order-programme-{programme_id}'), headers=headers).text
    assert back(programme) == order_href + '#order-programme-' + programme_id
