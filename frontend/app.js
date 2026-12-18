const loginView = document.querySelector('#login-view');
const storeView = document.querySelector('#store-view');
const grid = document.querySelector('#grid');
const search = document.querySelector('#search');
const cartOverlay = document.querySelector('#cart-overlay');
let activeCategory = null;
let cart = {};
let categories = [];
let products = [];
let catalogReady = false;
let currentUserId = null;
let currentUserName = '';
let cartUpdates = Promise.resolve();
let pendingUpdates = 0;
let submittingOrder = false;
const sessionChannel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('warehouse-session') : null;
if (sessionChannel) sessionChannel.onmessage = () => window.location.reload();

const escapeHtml = (value) => String(value).replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]);
const icon = (name) => `<i data-lucide="${name}"></i>`;
const refreshIcons = () => { if (window.lucide) window.lucide.createIcons(); };

function orderDraftStorageKey(userId) {
  return `warehouse-order-draft:${userId}`;
}

function saveOrderDraft() {
  if (!currentUserId) return;
  const form = document.querySelector('#order-form');
  localStorage.setItem(orderDraftStorageKey(currentUserId), JSON.stringify(Object.fromEntries(new FormData(form))));
}

function restoreOrderDraft() {
  if (!currentUserId) return;
  const saved = localStorage.getItem(orderDraftStorageKey(currentUserId));
  if (!saved) return;
  try {
    const values = JSON.parse(saved);
    const form = document.querySelector('#order-form');
    for (const [name, value] of Object.entries(values)) {
      const controls = form.querySelectorAll(`[name="${name}"]`);
      if (controls.length > 1) {
        for (const control of controls) control.checked = control.value === value;
      } else if (controls.length === 1) {
        controls[0].value = value;
      }
    }
    const isDelivery = form.querySelector('input[name="fulfillment"]:checked')?.value === 'Delivery';
    document.querySelector('#delivery-fields').hidden = !isDelivery;
    document.querySelector('#delivery-address').required = isDelivery;
  } catch {
    localStorage.removeItem(orderDraftStorageKey(currentUserId));
  }
}

function showView(authenticated, userId = null, userName = '') {
  loginView.hidden = authenticated;
  storeView.hidden = !authenticated;

  if (authenticated) {
    currentUserId = userId;
    currentUserName = userName;
    document.querySelector('#greeting-name').textContent = currentUserName;
    restoreOrderDraft();
    document.querySelector('#foreman').value = currentUserName;
    loadCatalog();
  } else {
    currentUserId = null;
    currentUserName = '';
    document.querySelector('#greeting-name').textContent = '';
    document.querySelector('#foreman').value = '';
    cart = {};
    catalogReady = false;
  }
}

async function refreshCart() {
  const response = await fetch('/api/cart');
  const result = await response.json();
  if (response.status === 401 || (response.ok && result.userId !== currentUserId)) {
    throw new Error('Your session changed. Refresh the page to continue.');
  }
  if (!response.ok) throw new Error(result.error || 'Unable to load your cart.');
  const validIds = new Set(products.map((product) => product.id));
  cart = Object.fromEntries(Object.entries(result.cart).filter(([id]) => validIds.has(id)));
}

async function loadCatalog() {
  catalogReady = false;
  grid.innerHTML = '';
  document.querySelector('#empty-state').hidden = true;
  const status = document.querySelector('#catalog-status');
  const message = document.querySelector('#catalog-message');
  const retry = document.querySelector('#retry-catalog');
  status.hidden = false;
  retry.hidden = true;
  message.textContent = 'Loading the catalog...';
  try {
    const response = await fetch('/api/catalog');
    const result = await response.json();
    if (response.status === 401) { showView(false); return; }
    if (!response.ok) throw new Error(result.error || 'Unable to load the catalog.');
    categories = result.categories.slice().sort((first, second) => first.name.localeCompare(second.name, undefined, { sensitivity: 'base', numeric: true }));
    products = result.products;
    const warnings = result.warnings || [];
    document.querySelector('#catalog-warnings').hidden = warnings.length === 0;
    document.querySelector('#catalog-warnings-summary').textContent = `${warnings.length} catalog ${warnings.length === 1 ? 'issue needs' : 'issues need'} review`;
    document.querySelector('#catalog-warnings-list').innerHTML = warnings.map((warning) => `<li>${escapeHtml(warning)}</li>`).join('');
    await refreshCart();
    catalogReady = true;
    status.hidden = true;
    render();
  } catch (error) {
    message.textContent = error.message || 'Unable to load the catalog.';
    retry.hidden = false;
  }
}

async function loadActiveJobs() {
    const dropdown = document.getElementById('project');
    let previousValue = dropdown.value;

    if (!previousValue && currentUserId) {
        try {
            const saved = JSON.parse(
                localStorage.getItem(orderDraftStorageKey(currentUserId)) || '{}'
            );
            previousValue = saved.project || '';
        } catch {
            previousValue = '';
        }
    }

    dropdown.disabled = true;
    dropdown.replaceChildren(
        new Option('Loading projects...', '')
    );

    try {
        const response = await fetch('/api/jobs', {
            cache: 'no-store'
        });

        if (!response.ok) {
            throw new Error('Could not load projects.');
        }

        const data = await response.json();

        dropdown.replaceChildren(
            new Option(
                data.jobs.length
                    ? 'Select a project'
                    : 'No active projects available',
                ''
            )
        );

        data.jobs.forEach(job => {
            dropdown.add(new Option(job, job));
        });

        if (data.jobs.includes(previousValue)) {
            dropdown.value = previousValue;
        }

    } catch (error) {
        console.error('Failed to load active jobs:', error);

        dropdown.replaceChildren(
            new Option('Unable to load projects', '')
        );

    } finally {
        dropdown.disabled = false;
    }
}

function quantityControl(product) {
  const quantity = cart[product.id] || 0;
  return `<div class="quantity" aria-label="Quantity for ${escapeHtml(product.name)}, ${escapeHtml(product.unit)}"><button type="button" data-action="decrease" data-id="${escapeHtml(product.id)}" aria-label="Remove one ${escapeHtml(product.unit)} of ${escapeHtml(product.name)}" ${quantity === 0 ? 'disabled' : ''}>${icon('minus')}</button><span aria-live="polite">${quantity}</span><button type="button" data-action="increase" data-id="${escapeHtml(product.id)}" aria-label="Add one ${escapeHtml(product.unit)} of ${escapeHtml(product.name)}">${icon('plus')}</button></div>`;
}

function productImage(product, className = '') {
  return `${icon('package')}${product.image ? `<img class="${className}" src="${escapeHtml(product.image)}" alt="${escapeHtml(product.name)}" loading="lazy">` : ''}`;
}

function render() {
  if (!catalogReady) return;
  const term = search.value.trim().toLowerCase();
  const category = categories.find((item) => item.id === activeCategory);
  const showingProducts = Boolean(category || term);
  document.querySelector('#breadcrumb-current').textContent = category ? category.name.toUpperCase() : term ? 'SEARCH RESULTS' : 'ALL CATEGORIES';
  document.querySelector('#page-title').textContent = category ? category.name : term ? 'Search results' : 'Equipment & supplies';
  document.querySelector('#page-description').textContent = category ? 'Items in this category.' : term ? 'Items matching your search.' : 'Browse by category.';
  document.querySelector('#section-title').textContent = category ? 'Items' : term ? 'Search results' : 'Categories';
  grid.className = showingProducts ? 'product-grid' : 'category-grid';

  if (showingProducts) {
    const matches = products.filter((product) => (!category || product.category === category.id) && `${product.name} ${product.unit} ${categories.find((item) => item.id === product.category)?.name || ''}`.toLowerCase().includes(term));
    document.querySelector('#results-count').textContent = `${String(matches.length).padStart(2, '0')} ${matches.length === 1 ? 'ITEM' : 'ITEMS'}`;
    grid.innerHTML = matches.map((product) => `<article class="product-card"><div class="product-image catalog-placeholder" tabindex="0" aria-label="${escapeHtml(product.name)}, unit: ${escapeHtml(product.unit)}">${productImage(product, 'catalog-product-image')}<div class="product-detail"><span>THE DETAILS</span><p>${escapeHtml(product.name)}<br>Unit: ${escapeHtml(product.unit)}${product.size ? `<br>Size: ${escapeHtml(product.size)}` : ''}${product.type ? `<br>Type: ${escapeHtml(product.type)}` : ''}</p></div></div><div class="product-info"><div><h3>${escapeHtml(product.name)}</h3><p>${escapeHtml(categories.find((item) => item.id === product.category)?.name || '')} · ${escapeHtml(product.unit)}${product.size ? ` · Size: ${escapeHtml(product.size)}` : ''}</p></div></div><div class="product-bottom"><span>QUANTITY / ${escapeHtml(product.unit.toUpperCase())}</span>${quantityControl(product)}</div></article>`).join('');
    document.querySelector('#empty-state').hidden = matches.length > 0;
    document.querySelector('#empty-message').textContent = term ? 'Try a different search or explore another category.' : 'There are no items in this category.';
    document.querySelector('#clear-search').hidden = !term;
  } else {
    const visibleCategories = categories;
    document.querySelector('#results-count').textContent = `${String(visibleCategories.length).padStart(2, '0')} CATEGORIES`;
    grid.innerHTML = visibleCategories.map((item) => `<button class="category-card" data-category="${escapeHtml(item.id)}"><span class="category-icon">${icon('boxes')}</span><span class="category-info"><strong>${escapeHtml(item.name)}</strong><small>${products.filter((product) => product.category === item.id).length} options</small></span><span class="category-arrow">${icon('chevron-right')}</span></button>`).join('');
    document.querySelector('#empty-state').hidden = true;
  }
  renderCart();
  refreshIcons();
}

function renderCart() {
  const count = Object.values(cart).reduce((sum, quantity) => sum + quantity, 0);
  document.querySelector('#cart-count').textContent = count;
  document.querySelector('#cart-button').setAttribute('aria-label', `Open cart, ${count} ${count === 1 ? 'item' : 'items'}`);
  document.querySelector('#drawer-count').textContent = `(${count})`;
  const selected = products.filter((product) => cart[product.id]);
  document.querySelector('#checkout-button').disabled = selected.length === 0 || pendingUpdates > 0;
  document.querySelector('#cart-items').innerHTML = selected.length ? selected.map((product) => `<article class="cart-item"><div class="cart-item-placeholder">${productImage(product, 'catalog-cart-image')}</div><div class="cart-item-info"><div><h3>${escapeHtml(product.name)}</h3><p>Unit: ${escapeHtml(product.unit)}${product.size ? ` · Size: ${escapeHtml(product.size)}` : ''}</p></div>${quantityControl(product)}</div></article>`).join('') : `<div class="cart-empty">${icon('shopping-cart')}<h3>Your cart is empty.</h3><p>Items you add will appear here.</p></div>`;
}

function changeQuantity(id, amount, container, action) {
  if (!products.some((product) => product.id === id)) return;
  const userId = currentUserId;
  pendingUpdates += 1;
  renderCart();
  cartUpdates = cartUpdates.then(async () => {
    if (userId !== currentUserId) return;
    const response = await fetch('/api/cart', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Cart-User': userId }, body: JSON.stringify({ productId: id, delta: amount }) });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'Unable to save your cart.');
    if (userId !== currentUserId || result.userId !== userId) return;
    const validIds = new Set(products.map((product) => product.id));
    cart = Object.fromEntries(Object.entries(result.cart).filter(([productId]) => validIds.has(productId)));
  }).catch((error) => {
    if (userId === currentUserId) alert(error.message || 'Unable to save your cart. Please try again.');
  }).finally(() => {
    pendingUpdates -= 1;
    if (userId !== currentUserId) return;
    render();
    const buttons = [...document.querySelectorAll(`${container} [data-action]`)];
    const target = buttons.find((item) => item.dataset.id === id && item.dataset.action === action && !item.disabled)
      || buttons.find((item) => item.dataset.id === id && !item.disabled)
      || (container === '#cart-items' ? document.querySelector('#close-cart') : null);
    target?.focus({ preventScroll: true });
  });
}

function closeCart() {
  cartOverlay.hidden = true;
  document.body.classList.remove('drawer-open');
  showCartStep();
  document.querySelector('#cart-button').focus();
}

function showCartStep() {
  document.querySelector('#order-form').hidden = true;
  document.querySelector('#cart-items').hidden = false;
  document.querySelector('#cart-footer').hidden = false;
}

function localDateValue() {
  const date = new Date();
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
}

function orderSubmissionKey() {
  const storageKey = `warehouse-order-submission:${currentUserId}`;
  let submissionId = localStorage.getItem(storageKey);
  if (!submissionId) {
    submissionId = crypto.randomUUID();
    localStorage.setItem(storageKey, submissionId);
  }
  return { storageKey, submissionId };
}

document.querySelector('#checkout-button').addEventListener('click', async () => {
  if (!Object.values(cart).some((quantity) => quantity > 0)) return;
  try { await cartUpdates; await refreshCart(); render(); }
  catch (error) { alert(error.message || 'Unable to load your cart.'); return; }
  if (!Object.values(cart).some((quantity) => quantity > 0)) return;
  const neededBy = document.querySelector('#needed-by');
  neededBy.min = localDateValue();
  if (!neededBy.value) neededBy.value = neededBy.min;

  await loadActiveJobs();
  document.querySelector('#foreman').value = currentUserName;

  document.querySelector('#cart-items').hidden = true;
  document.querySelector('#cart-footer').hidden = true;
  document.querySelector('#order-form').hidden = false;
  document.querySelector('#project').focus();
});
document.querySelector('#back-to-cart').addEventListener('click', () => { showCartStep(); document.querySelector('#checkout-button').focus(); });
document.querySelector('#order-form').addEventListener('change', () => {
  const isDelivery = document.querySelector('input[name="fulfillment"]:checked').value === 'Delivery';
  document.querySelector('#delivery-fields').hidden = !isDelivery;
  document.querySelector('#delivery-address').required = isDelivery;
  saveOrderDraft();
});

document.querySelector('#submit-order').addEventListener('click', async (event) => {
  if (submittingOrder) return;
  const form = document.querySelector('#order-form');
  const feedback = document.querySelector('#submit-feedback');
  const showSubmissionFeedback = (message, state) => {
    feedback.textContent = message;
    feedback.dataset.state = state;
    feedback.hidden = false;
  };
  for (const field of form.querySelectorAll('input[required]:not([type="radio"]), textarea[required]')) {
    field.setCustomValidity(field.value.trim() ? '' : 'Please fill out this field.');
  }
  if (!form.reportValidity()) return;
  if (pendingUpdates > 0) {
    showSubmissionFeedback('Please wait for your cart changes to finish saving.', 'error');
    return;
  }
  const selected = products.filter((product) => Number.isInteger(cart[product.id]) && cart[product.id] > 0);
  if (!selected.length) {
    showCartStep();
    return;
  }
  const details = new FormData(form);
  const button = event.currentTarget;
  submittingOrder = true;
  button.disabled = true;
  showSubmissionFeedback('Submitting your order. Please wait for confirmation.', 'pending');
  try {
    const { storageKey, submissionId } = orderSubmissionKey();
    const response = await fetch('/api/orders', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Cart-User': currentUserId, 'Idempotency-Key': submissionId },
      body: JSON.stringify({
        foreman: details.get('foreman'),
        project: details.get('project'),
        neededBy: details.get('neededBy'),
        fulfillment: details.get('fulfillment'),
        address: details.get('address') || '',
        notes: details.get('notes') || '',
      }),
    });
    const result = await response.json();
    if (!response.ok) {
      const partialRows = [result.partialResult?.index_sheet, ...(result.partialResult?.transaction_sheets || [])]
        .filter((row) => row?.row_id)
        .map((row) => `${row.sheet_id}: ${row.row_id}`);
      const created = partialRows.length ? ` Created rows: ${partialRows.join(', ')}.` : '';
      const guidance = result.retryable === false ? ' Do not retry until you have checked the indicated sheet.' : ' You can retry; confirmed rows will not be recreated.';
      showSubmissionFeedback(`${result.error || 'Unable to submit the order.'}${created}${guidance}`, 'error');
      return;
    }
    if (result.cartCleared !== false) cart = {};
    else await refreshCart();
    form.reset();
    document.querySelector('#delivery-fields').hidden = true;
    document.querySelector('#delivery-address').required = false;
    localStorage.removeItem(orderDraftStorageKey(currentUserId));
    localStorage.removeItem(storageKey);
    render();
    showSubmissionFeedback(
      result.cartCleared === false
        ? 'Order submitted successfully. The saved cart could not be cleared; do not submit this order again.'
        : 'Order submitted successfully.',
      'success',
    );
  } catch (error) {
    showSubmissionFeedback(error.message || 'Unable to submit the order. Your order details are still available.', 'error');
  } finally {
    submittingOrder = false;
    button.disabled = false;
  }
});

document.querySelector('#order-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  for (const field of event.currentTarget.querySelectorAll('input[required]:not([type="radio"]), textarea[required]')) {
    field.setCustomValidity(field.value.trim() ? '' : 'Please fill out this field.');
  }
  if (!event.currentTarget.reportValidity()) return;
  const selected = products.filter((product) => cart[product.id]);
  if (!selected.length) { showCartStep(); return; }
  const details = new FormData(event.currentTarget);
  const groups = categories.map((category) => ({
    category,
    items: selected.filter((product) => product.category === category.id).sort((first, second) => first.name.localeCompare(second.name) || first.unit.localeCompare(second.unit))
  })).filter((group) => group.items.length);
  const date = new Intl.DateTimeFormat('en-US', { year: 'numeric', month: 'short', day: 'numeric' }).format(new Date());
  const notes = details.get('notes').trim();
  document.querySelector('#print-invoice').innerHTML = `<header class="invoice-header"><img class="invoice-logo" src="/organization-logo" alt="Eagle Abatement & Demolition LLC logo"><div class="invoice-company">Eagle Abatement &amp; Demolition LLC</div><h1>Equipment request</h1><p class="invoice-date">${escapeHtml(date)}</p></header><dl class="invoice-details"><div><dt>Foreman</dt><dd>${escapeHtml(details.get('foreman').trim())}</dd></div><div><dt>Job</dt><dd>${escapeHtml(details.get('project'))}</dd></div><div><dt>Ready by</dt><dd>${escapeHtml(details.get('neededBy'))}</dd></div><div><dt>Pickup or delivery</dt><dd>${escapeHtml(details.get('fulfillment'))}</dd></div></dl>${notes ? `<section class="invoice-notes"><strong>Foreman notes</strong><p>${escapeHtml(notes)}</p></section>` : ''}<table class="invoice-table"><thead><tr><th>Item name</th><th class="numeric">Qty</th><th>Unit</th><th>Size</th><th class="numeric">Qty picked up</th><th class="numeric">Qty received</th></tr></thead><tbody>${groups.map(({category, items}) => `<tr class="invoice-category"><th colspan="6">${escapeHtml(category.name)}</th></tr>${items.map((product) => `<tr><td>${escapeHtml(product.name)}</td><td class="numeric">${cart[product.id]}</td><td>${escapeHtml(product.unit)}</td><td>${escapeHtml(product.size || '')}</td><td class="blank-entry"></td><td class="blank-entry"></td></tr>`).join('')}`).join('')}</tbody></table>`;
  await Promise.all([...document.querySelectorAll('#print-invoice img')].map((image) => image.decode().catch(() => {})));
  window.print();
});
document.querySelector('#order-form').addEventListener('input', (event) => {
  if (event.target.setCustomValidity) event.target.setCustomValidity('');
  saveOrderDraft();
});

document.querySelector('#login-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const button = event.currentTarget.querySelector('button');
  const error = document.querySelector('#login-error');
  button.disabled = true;
  error.hidden = true;
  try {
    const response = await fetch('/api/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username: document.querySelector('#username').value, password: document.querySelector('#password').value }) });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'Unable to sign in. Please try again.');
    document.querySelector('#password').value = '';
    sessionChannel?.postMessage('changed');
    showView(true, result.userId, result.name);
  } catch (exception) {
    error.textContent = exception.message || 'Unable to connect. Please try again.';
    error.hidden = false;
  } finally { button.disabled = false; }
});

document.querySelector('#logout-button').addEventListener('click', async () => {
  try {
    await cartUpdates;
    const response = await fetch('/api/logout', { method: 'POST' });
    if (!response.ok) throw new Error('Sign out failed.');
    sessionChannel?.postMessage('changed');
    search.value = '';
    activeCategory = null;
    catalogReady = false;
    categories = [];
    products = [];
    document.querySelector('#order-form').reset();
    document.querySelector('#delivery-fields').hidden = true;
    document.querySelector('#delivery-address').required = false;
    showView(false);
  } catch (error) { alert('Could not sign out. Please try again.'); }
});
document.querySelector('#home-link').addEventListener('click', (event) => { event.preventDefault(); activeCategory = null; search.value = ''; render(); });
document.querySelector('#all-categories').addEventListener('click', () => { activeCategory = null; search.value = ''; render(); });
document.querySelector('#home-button').addEventListener('click', () => {
  activeCategory = null;
  search.value = '';
  if (!cartOverlay.hidden) closeCart();
  if (catalogReady) render();
  window.scrollTo({ top: 0, behavior: 'smooth' });
});
document.querySelector('#clear-search').addEventListener('click', () => { search.value = ''; render(); search.focus(); });
document.querySelector('#retry-catalog').addEventListener('click', loadCatalog);
document.addEventListener('error', (event) => {
  if (event.target instanceof HTMLImageElement && event.target.matches('.catalog-product-image, .catalog-cart-image')) event.target.hidden = true;
}, true);
search.addEventListener('input', render);
grid.addEventListener('click', (event) => {
  const categoryButton = event.target.closest('[data-category]');
  if (categoryButton) { activeCategory = categoryButton.dataset.category; search.value = ''; render(); window.scrollTo({ top: 0, behavior: 'smooth' }); }
});
document.addEventListener('click', (event) => {
  const button = event.target.closest('[data-action]');
  if (button) {
    const container = button.closest('#cart-items') ? '#cart-items' : '#grid';
    const { id, action } = button.dataset;
    changeQuantity(id, action === 'increase' ? 1 : -1, container, action);
  }
});
document.querySelector('#cart-button').addEventListener('click', async () => {
  try { await cartUpdates; await refreshCart(); render(); }
  catch (error) { alert(error.message || 'Unable to load your cart.'); return; }
  cartOverlay.hidden = false; document.body.classList.add('drawer-open'); document.querySelector('#close-cart').focus();
});
document.querySelector('#close-cart').addEventListener('click', closeCart);
document.querySelector('#cart-backdrop').addEventListener('click', closeCart);
document.querySelector('#continue-shopping').addEventListener('click', closeCart);
document.addEventListener('keydown', (event) => { if (event.key === 'Escape' && !cartOverlay.hidden) closeCart(); });

fetch('/api/session').then((response) => { if (!response.ok) throw new Error('Session unavailable'); return response.json(); }).then((result) => showView(result.authenticated, result.userId, result.name)).catch(() => showView(false));
refreshIcons();