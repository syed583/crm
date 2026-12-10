/* Long drop-downs (20 or more choices) become a small box with a search field and a short scrolling list, instead of a full-screen list.
   The real <select> stays in the page (hidden), so forms, change handlers and "submit on change" keep working. Add data-plain to opt out. */
(function () {
  var MIN = 20, openBox = null;
  function close() { if (openBox) { openBox.classList.remove('open'); openBox = null; } }
  document.addEventListener('click', function (e) { if (openBox && !openBox.contains(e.target)) { close(); } });
  function build(select) {
    if (select.dataset.ssDone || select.hasAttribute('data-plain') || select.multiple || select.options.length < MIN) { return; }
    select.dataset.ssDone = '1';
    var wrap = document.createElement('div'); wrap.className = 'ss';
    var input = document.createElement('input'); input.type = 'text'; input.className = 'ss-input'; input.autocomplete = 'off'; input.spellcheck = false;
    input.setAttribute('role', 'combobox'); input.setAttribute('aria-label', select.getAttribute('aria-label') || 'Choose');
    var list = document.createElement('div'); list.className = 'ss-list'; list.setAttribute('role', 'listbox');
    var empty = document.createElement('div'); empty.className = 'ss-empty'; empty.textContent = 'Nothing matches'; empty.hidden = true;
    var items = [], active = -1;
    Array.prototype.forEach.call(select.options, function (o, i) {
      var d = document.createElement('div'); d.className = 'ss-item'; d.textContent = o.text; d.dataset.value = o.value; d.dataset.index = i; d.setAttribute('role', 'option');
      if (o.disabled) { d.classList.add('off'); }
      d.addEventListener('mousedown', function (e) { e.preventDefault(); if (!o.disabled) { choose(i); } });
      list.appendChild(d); items.push(d);
    });
    list.appendChild(empty);
    select.parentNode.insertBefore(wrap, select); wrap.appendChild(input); wrap.appendChild(list); wrap.appendChild(select);
    select.style.display = 'none';
    var shown = function () { return items.filter(function (d) { return !d.hidden; }); };
    function label() { var o = select.options[select.selectedIndex]; return o && o.value !== '' ? o.text : ''; }
    function placeholder() { var o = select.options[0]; return o && o.value === '' ? o.text : 'Search and choose'; }
    function mark() { items.forEach(function (d, i) { d.classList.toggle('sel', i === select.selectedIndex); }); }
    function highlight(n) { var v = shown(); if (!v.length) { active = -1; return; } active = (n + v.length) % v.length; v.forEach(function (d, i) { d.classList.toggle('act', i === active); }); v[active].scrollIntoView({ block: 'nearest' }); }
    function filter() {
      var q = input.value.trim().toLowerCase(), any = false;
      items.forEach(function (d) { var ok = !q || d.textContent.toLowerCase().indexOf(q) >= 0; d.hidden = !ok; any = any || ok; });
      empty.hidden = any; highlight(0);
    }
    function openList() { if (openBox && openBox !== wrap) { close(); } wrap.classList.add('open'); openBox = wrap; input.select(); filter(); var s = list.querySelector('.sel'); if (s && !s.hidden) { s.scrollIntoView({ block: 'nearest' }); } }
    function choose(i) {
      var changed = select.selectedIndex !== i; select.selectedIndex = i; input.value = label(); mark(); close(); input.blur();
      if (changed) { select.dispatchEvent(new Event('change', { bubbles: true })); }
    }
    input.placeholder = placeholder(); input.value = label(); mark();
    input.addEventListener('focus', openList); input.addEventListener('click', openList);
    input.addEventListener('input', function () { wrap.classList.add('open'); openBox = wrap; filter(); });
    input.addEventListener('keydown', function (e) {
      if (e.key === 'ArrowDown') { e.preventDefault(); if (!wrap.classList.contains('open')) { openList(); } else { highlight(active + 1); } }
      else if (e.key === 'ArrowUp') { e.preventDefault(); highlight(active - 1); }
      else if (e.key === 'Enter') { var v = shown(); if (wrap.classList.contains('open') && v[active]) { e.preventDefault(); choose(Number(v[active].dataset.index)); } }
      else if (e.key === 'Escape') { input.value = label(); close(); input.blur(); }
    });
    input.addEventListener('blur', function () { setTimeout(function () { input.value = label(); close(); }, 120); });
    select.addEventListener('change', function () { input.value = label(); mark(); });
  }
  function run() { document.querySelectorAll('select').forEach(build); }
  if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', run); } else { run(); }
  window.searchSelect = run;      // call again after adding a select to the page
})();
