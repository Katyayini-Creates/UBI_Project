const $ = id => document.getElementById(id);
const element = (tag, text, className) => {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
};
const shown = value => value ?? 'Not identified';
let firms = [], firm = '', client = '', version = 0, poll;

const clientPath = suffix => '/api/clients/' + encodeURIComponent(client) + suffix;
const documentPath = (id, suffix) => '/api/documents/' + encodeURIComponent(id) + suffix;

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options, headers: { ...options.headers, 'X-Practice-Desk': '1' }
  });
  const body = response.status === 204 ? {} : await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(new Error(body.detail || 'Request failed.'), { status: response.status });
  return body;
}

const post = (path, body) => api(path, {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
});

function link(label, id, suffix) {
  const node = element('a', label);
  node.href = documentPath(id, suffix);
  node.target = '_blank';
  node.rel = 'noopener';
  return node;
}

function fileLink(id, page) {
  return link('Open original' + (page ? ' at page ' + page : ''), id, '/file' + (page ? '#page=' + Number(page) : ''));
}

function workspaceError(error) {
  $('workspaceMessage').textContent = error.message;
}

async function loadDocuments(current) {
  if (!client || current !== version) return;
  const { documents } = await api(clientPath('/documents'));
  if (current !== version) return;
  const ready = documents.filter(doc => doc.status === 'Ready');
  $('count').textContent = documents.length;
  $('ready').textContent = ready.length;
  $('failed').textContent = documents.filter(doc => doc.status === 'Failed').length;
  const selected = $('searchScope').value;
  $('searchScope').replaceChildren(new Option('All Ready documents', ''),
    ...ready.map(doc => new Option(doc.filename, doc.id)));
  if (ready.some(doc => doc.id === selected)) $('searchScope').value = selected;
  $('docs').replaceChildren(...documents.map(doc => {
    const row = element('div', null, 'doc');
    const title = element('div');
    title.append(element('b', doc.filename), element('div',
      [doc.stage, 'Attempt ' + doc.attempts, doc.error].filter(Boolean).join(' · '), 'small'));
    const actions = element('div');
    actions.append(element('span', doc.status, 'pill ' + doc.status));
    if (doc.status === 'Ready') {
      const button = element('button', 'Inspect', 'secondary');
      button.onclick = () => inspect(doc.id, current).catch(workspaceError);
      actions.append(button);
    } else if (doc.status === 'Failed' && doc.attempts < 3) {
      const button = element('button', 'Retry', 'secondary');
      button.onclick = async () => {
        try { await post(documentPath(doc.id, '/retry'), {}); await loadDocuments(current); }
        catch (error) { if (current === version) workspaceError(error); }
      };
      actions.append(button);
    }
    row.append(title, actions);
    return row;
  }));
  if (!documents.length) $('docs').textContent = 'No documents uploaded yet.';
  clearTimeout(poll);
  if (documents.some(doc => ['Queued', 'Processing'].includes(doc.status))) {
    poll = setTimeout(() => loadDocuments(current).catch(workspaceError), 750);
  }
}

function detail(label, value) {
  const node = element('p', label + ': ');
  node.append(element('b', shown(value)));
  return node;
}

function structuredDetails(value, id) {
  const section = element('div', null, 'result');
  const fields = (labels) => Object.entries(labels).forEach(([label, key]) =>
    section.append(detail(label, value[key]?.value)));
  if (value.document_type === 'gst_registration') {
    section.append(element('h3', 'GST registration'));
    fields({ 'Legal name': 'legal_name', 'Trade name': 'trade_name', GSTIN: 'gstin',
      Status: 'registration_status', Constitution: 'constitution', 'Effective date': 'effective_from',
      'Main activity': 'main_activity' });
    section.append(element('h4', 'Premises'));
    value.premises.forEach(row => section.append(element('p', [row.role, row.code, row.location_activity].join(' · '))));
    section.append(element('h4', 'Classifications'));
    value.classifications.forEach(row => section.append(element('p', [row.code, row.description, row.remarks].join(' · '))));
  } else if (value.document_type === 'gst_register') {
    section.append(element('h3', 'GST register'), detail('Tax lines', value.tax_lines.length));
    section.append(table(['Row', 'Section', 'Document', 'Counterparty', 'Taxable', 'Tax', 'Gross'],
      value.tax_lines.map(row => [row.row_number, row.section, row.invoice_number, row.counterparty, row.taxable_amount,
        row.tax_amount, row.gross_amount])));
  } else if (['invoice', 'credit_note'].includes(value.document_type)) {
    section.append(element('h3', value.document_type === 'credit_note' ? 'Credit note' : 'Invoice'));
    fields({ Seller: 'vendor', 'Invoice number': 'invoice_number', 'Bill-to': 'buyer',
      GSTIN: 'gstin', Manufacturer: 'manufacturer', Date: 'date', Currency: 'currency' });
    section.append(detail('Printed amount due', value.totals.amount_due),
      detail('Printed taxable amount', value.totals.net_taxable_value),
      detail('Sum of extracted rows', value.totals.line_items_sum));
    if (value.original_invoice_reference) {
      const reference = value.original_invoice_link;
      section.append(detail('Original invoice reference', value.original_invoice_reference.value));
      section.append(reference ? fileLink(reference.document_id, reference.page) :
        element('p', 'No unique matching original invoice in this workspace.'));
    }
    section.append(table(['SKU', 'Description', 'Quantity', 'Unit', 'Unit price', 'Amount', 'Page'],
      value.line_items.map(row => [row.sku, row.description, row.quantity, row.unit, row.unit_price,
        row.amount, row.source?.document_page])));
  } else {
    section.append(element('h3', 'Transcription only'));
  }
  (value.validation?.warnings ?? []).forEach(warning => section.append(element('p', warning)));
  section.append(link('Open structured JSON', id, '/invoice'));
  return section;
}

function table(headers, rows) {
  const details = element('details');
  const frame = element('div');
  frame.style.overflowX = 'auto';
  const grid = element('table');
  const head = element('tr');
  head.append(...headers.map(label => element('th', label)));
  grid.append(head);
  for (const row of rows) {
    const line = element('tr');
    line.append(...row.map(value => element('td', value ?? '—')));
    grid.append(line);
  }
  frame.append(grid);
  details.append(element('summary', 'View ' + rows.length + ' extracted rows'), frame);
  return details;
}

async function inspect(id, current) {
  const [document, structured] = await Promise.all([
    api(documentPath(id, '/pages')), api(documentPath(id, '/invoice'))
  ]);
  if (current !== version) return;
  $('inspect').replaceChildren(element('h3', document.filename), fileLink(id),
    structuredDetails(structured.invoice, id));
  for (const page of document.pages) {
    const card = element('section', null, 'result');
    card.append(element('h4', 'Page ' + page.page_number), fileLink(id, page.page_number),
      element('p', page.extraction_method), element('pre', page.text));
    $('inspect').append(card);
  }
}

async function openWorkspace() {
  const current = ++version;
  clearTimeout(poll);
  for (const id of ['docs', 'answer', 'inspect', 'workspaceMessage', 'uploadResults']) $(id).replaceChildren();
  for (const id of ['count', 'ready', 'failed']) $(id).textContent = '0';
  $('question').value = $('file').value = '';
  $('searchScope').replaceChildren(new Option('All Ready documents', ''));
  $('upload').disabled = $('ask').disabled = true;
  const { clients } = await api('/api/clients?firm_id=' + encodeURIComponent(firm));
  if (current !== version) return;
  if (!clients.some(item => item.id === client)) client = clients[0]?.id ?? '';
  $('clients').replaceChildren(...clients.map(item => {
    const button = element('button', item.name, 'client' + (client === item.id ? ' active' : ''));
    button.onclick = () => { client = item.id; openWorkspace().catch(workspaceError); };
    return button;
  }));
  $('clientTitle').textContent = clients.find(item => item.id === client)?.name ?? 'No client workspace selected';
  const manages = ['owner', 'admin'].includes(firms.find(item => item.id === firm)?.role);
  $('createClient').hidden = !manages;
  $('assignClient').hidden = !manages || !client;
  $('upload').disabled = $('ask').disabled = !client;
  if (client) await loadDocuments(current);
}

async function bootstrap() {
  try {
    const me = await api('/api/me');
    firms = me.firms;
    $('who').textContent = me.user.name;
    $('firm').replaceChildren(...firms.map(item => new Option(item.name, item.id)));
    firm = firms[0]?.id ?? '';
    client = '';
    $('auth').hidden = true;
    $('workspace').hidden = $('logout').hidden = false;
    if (firm) await openWorkspace();
  } catch (error) {
    if (error.status !== 401) throw error;
    $('auth').hidden = false;
    $('workspace').hidden = $('logout').hidden = true;
  }
}

$('firm').onchange = event => {
  firm = event.target.value; client = ''; openWorkspace().catch(workspaceError);
};
for (const action of ['login', 'signup']) {
  $(action).onsubmit = async event => {
    event.preventDefault();
    $('authError').textContent = '';
    try {
      await post('/api/' + action, Object.fromEntries(new FormData(event.currentTarget)));
      $(action).reset();
      await bootstrap();
    } catch (error) { $('authError').textContent = error.message; }
  };
}
$('logout').onclick = () => post('/api/logout', {}).then(() => location.reload()).catch(workspaceError);
$('createClient').onsubmit = async event => {
  event.preventDefault();
  const current = version;
  try {
    const created = await post('/api/clients', { firm_id: firm, ...Object.fromEntries(new FormData(event.currentTarget)) });
    if (current !== version) return;
    $('createClient').reset(); client = created.id; await openWorkspace();
  } catch (error) { workspaceError(error); }
};
$('assignClient').onsubmit = async event => {
  event.preventDefault();
  const current = version;
  try {
    await post(clientPath('/assignments'), Object.fromEntries(new FormData(event.currentTarget)));
    if (current !== version) return;
    $('assignClient').reset(); $('workspaceMessage').textContent = 'Account assigned.';
  } catch (error) { workspaceError(error); }
};

$('upload').onclick = async () => {
  const files = [...$('file').files];
  const current = version;
  if (!files.length || files.length > 10) { $('uploadResults').textContent = 'Choose 1 to 10 files.'; return; }
  const body = new FormData();
  files.forEach(file => body.append('files', file));
  try {
    const { results } = await api(clientPath('/documents/batch'), { method: 'POST', body });
    if (current !== version) return;
    $('uploadResults').replaceChildren(...results.map(item => element('p', item.filename + ' · ' +
      (item.error || [item.status, item.document_id, item.duplicate ? 'existing upload' : ''].filter(Boolean).join(' · ')))));
    $('file').value = '';
    await loadDocuments(current);
  } catch (error) { if (current === version) $('uploadResults').textContent = error.message; }
};
$('ask').onclick = async () => {
  const question = $('question').value.trim();
  const current = version;
  if (!question) return;
  try {
    const result = await post(clientPath('/search'), { question, document_id: $('searchScope').value || null });
    if (current !== version) return;
    $('answer').replaceChildren(element('p', result.answer, 'result'));
    if (result.cache) $('answer').append(element('p', 'Query reuse: ' + result.cache, 'small'));
    for (const evidence of result.results) {
      const card = element('section', null, 'result');
      card.append(element('b', evidence.document + ' · Page ' + evidence.page), element('pre', evidence.passage));
      if (evidence.context) card.append(element('p', 'Context: ' + evidence.context));
      card.append(fileLink(evidence.document_id, evidence.page));
      $('answer').append(card);
    }
  } catch (error) { if (current === version) $('answer').textContent = error.message; }
};

bootstrap().catch(error => { $('auth').hidden = false; $('authError').textContent = error.message; });
