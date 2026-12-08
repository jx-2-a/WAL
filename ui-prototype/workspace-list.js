class WorkspaceList {
 constructor(root, options) {
  // Each page supplies columns, row keys and its own domain actions.
  this.root = root;
  this.options = options;
  this.items = [];
  this.scope = 0;
  this.selected = new Set();
  this.page = 0;
  this.filter = 0;
  this.sort = 0;
  this.query = '';
  this.managing = false;
  this.deleting = false;
  this.render();
 }

 setItems(items, reset = false) {
  // Keep valid selections across data refreshes and pagination.
  this.items = items;
  if (reset) {
   this.scope++;
   this.selected.clear();
   this.page = 0;
   this.filter = 0;
   this.sort = 0;
   this.query = '';
   this.managing = false;
  } else {
   const keys = new Set(items.map(this.options.key));
   for (const key of this.selected) if (!keys.has(key)) this.selected.delete(key);
  }
  this.render();
 }

 visibleItems() {
  // Never mutate the backing collection when sorting for display.
  const filter = this.options.filters?.[this.filter]?.match;
  const sort = this.options.sorts?.[this.sort]?.compare;
  const query = this.query.trim().toLocaleLowerCase();
  const visible = this.items.filter(item =>
   (!this.options.match || this.options.match(item)) &&
   (!filter || filter(item)) && (!query || this.options.search.match(item, query)));
  return sort ? visible.sort(sort) : visible;
 }

 button(label, action, disabled = false) {
  // All commands and row actions share the workspace button styling.
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = label;
  button.disabled = disabled;
  button.onclick = action;
  return button;
 }

 changeView(change, focusKey) {
  // Restore focus to the matching control when a view update rebuilds the list.
  change();
  this.render();
  const control = [...this.root.querySelectorAll('[data-list-focus]')]
   .find(element => element.dataset.listFocus === focusKey);
  control?.focus({preventScroll: true});
 }

 toolbar(visible) {
  // Management replaces regular commands with bulk operations.
  const toolbar = document.createElement('div');
  toolbar.className = 'list-control-toolbar project-actions';
  const heading = document.createElement('div');
  heading.className = 'list-control-heading';
  if (this.options.title) {
   const title = document.createElement('h2');
   title.textContent = this.options.title;
   heading.append(title);
   if (this.options.note) heading.append(this.options.note);
   toolbar.append(heading);
  }
  if (this.managing) {
   const all = visible.length > 0 && visible.every(item => this.selected.has(this.options.key(item)));
   const select = this.iconButton(all ? 'deselect' : 'select', all ? '取消全选' : '全选', () => this.changeView(() => {
    for (const item of visible) {
     const key = this.options.key(item);
     if (all) this.selected.delete(key);
     else this.selected.add(key);
    }
   }, 'all'), !visible.length || this.deleting);
   select.dataset.listFocus = 'all';
   const minimum = this.options.minimumRows ?? 0;
   const tooFew = this.items.length - this.selected.size < minimum;
   const remove = this.iconButton('delete', '删除', () => this.deleteSelected(), !this.selected.size || this.deleting || tooFew);
   remove.classList.add('danger');
   remove.dataset.listFocus = 'delete';
   const exit = this.iconButton('exit', '退出管理', () => this.changeView(() => {
    this.managing = false;
    this.selected.clear();
   }, 'manage'), this.deleting);
   exit.dataset.listFocus = 'exit';
   const count = document.createElement('span');
   count.className = 'muted list-selection-count';
   count.setAttribute('role', 'status');
   count.textContent = '已选 ' + this.selected.size + ' 条' + (tooFew ? '，至少保留 ' + minimum + ' 条' : '');
   heading.append(count);
   if (!heading.parentNode) toolbar.append(heading);
   toolbar.append(select, remove, exit);
   return toolbar;
  }
  if (this.options.search) {
   const input = document.createElement('input');
   input.type = 'search';
   input.className = 'list-control-search';
   input.value = this.query;
   input.placeholder = this.options.search.label;
   input.setAttribute('aria-label', this.options.search.label);
   input.dataset.listFocus = 'search';
   const updateSearch = () => {
    if (input.value === this.query) return;
    const start = input.selectionStart;
    const end = input.selectionEnd;
    this.changeView(() => {
     this.query = input.value;
     this.page = 0;
     this.selected.clear();
    }, 'search');
    this.root.querySelector('[data-list-focus="search"]')?.setSelectionRange(start, end);
   };
   input.oninput = event => {
    if (!event.isComposing) updateSearch();
   };
   input.oncompositionend = updateSearch;
   toolbar.append(input);
  }
  for (const [field, label, choices, active] of [
   ['filter', '筛选', this.options.filters, this.filter],
   ['sort', '排序', this.options.sorts, this.sort]
  ]) {
   if (!choices?.length) continue;
   const extraActive = field === 'filter' && this.options.hasExtraFilter?.();
   const caption = active ? label + '：' + choices[active].label : extraActive ? '筛选：已设置条件' : label;
   const button = this.iconButton(field, caption, () => this.openViewOptions(field, label, choices, button));
   button.dataset.listFocus = field;
   if (active || extraActive) button.dataset.active = 'true';
   toolbar.append(button);
  }
  for (const action of this.options.actions ?? []) {
   const disabled = action.disabled?.();
   const button = action.icon
    ? this.iconButton(action.icon, action.label, action.run, disabled)
    : this.button(action.label, action.run, disabled);
   if (action.id) button.id = action.id;
   toolbar.append(button);
  }
  if (this.options.onDelete) {
   const manage = this.iconButton('manage', '管理模式', () => this.changeView(() => {
    this.managing = true;
   }, 'exit'));
   manage.dataset.listFocus = 'manage';
   toolbar.append(manage);
  }
  return toolbar;
 }

 iconButton(icon, label, action, disabled = false) {
  // Keep the visible icon compact while providing a name and hover title.
  const button = this.button('', action, disabled);
  button.className = 'list-icon-button';
  button.title = label;
  button.setAttribute('aria-label', label);
  const glyph = document.createElement('span');
  glyph.className = 'list-icon list-icon-' + icon;
  glyph.setAttribute('aria-hidden', 'true');
  button.append(glyph);
  return button;
 }

 openViewOptions(field, title, choices, anchor) {
  // Filters and sorting share the same dialog as short details.
  const panel = field === 'filter' ? this.options.filterPanel : null;
  const choicesView = document.createElement('div');
  choicesView.className = 'list-control-options';
  for (const [index, item] of choices.entries()) {
   const choice = this.button(item.label, () => {
    this[field] = index;
    this.page = 0;
    if (panel) {
     for (const button of choicesView.children) button.setAttribute('aria-pressed', String(button === choice));
     this.render();
    } else {
     dialog.close();
     this.changeView(() => {}, field);
    }
   });
   if (panel) choice.dataset.filterChoice = '';
   choice.setAttribute('aria-pressed', String(this[field] === index));
   choicesView.append(choice);
  }
  const content = panel ? document.createElement('div') : choicesView;
  if (panel) {
   content.className = 'stack';
   content.append(choicesView, panel);
  }
  const dialog = this.openDialog(title, content, anchor);
  if (panel) dialog.addEventListener('close', () => {
   this.root.querySelector('[data-list-focus="filter"]')?.focus({preventScroll: true});
  }, {once: true});
 }

 openDialog(title, content, anchor) {
  // Native modality blocks interaction behind the dialog without a colored backdrop.
  const dialog = document.createElement('dialog');
  dialog.className = 'list-control-dialog';
  dialog.setAttribute('aria-label', title);
  const heading = document.createElement('div');
  heading.className = 'list-control-dialog-header';
  const name = document.createElement('h2');
  name.textContent = title;
  name.tabIndex = -1;
  const close = this.iconButton('close', '关闭', () => dialog.close());
  heading.append(name, close);
  dialog.append(heading, content);
  dialog.addEventListener('close', () => {
   dialog.remove();
   if (anchor?.isConnected) anchor.focus({preventScroll: true});
  }, {once: true});
  document.body.append(dialog);
  dialog.showModal();
  name.focus({preventScroll: true});
  return dialog;
 }

 openDetails(item, anchor) {
  // Let the caller host large records in an independent page.
  const details = this.options.details;
  const title = details.title(item);
  const content = details.content(item);
  if (details.mode?.(item) === 'page' && details.openPage) {
   details.openPage(title, content, anchor);
   return;
  }
  this.openDialog(title, content, anchor);
 }

 rowMenu(item, number, actions = this.options.rowActions ?? [], details = this.options.details) {
  // Use the top layer so menus are not clipped by the scrollable table.
  const host = document.createElement('div');
  host.className = 'list-control-menu-host';
  const menu = document.createElement('div');
  menu.className = 'list-control-menu';
  menu.popover = 'auto';
  menu.setAttribute('role', 'group');
  menu.setAttribute('aria-label', '条目操作');
  const toggle = this.button('', () => {
   if (menu.matches(':popover-open')) {
    menu.hidePopover();
    return;
   }
   menu.showPopover({source: toggle});
   const rect = toggle.getBoundingClientRect();
   const width = menu.offsetWidth;
   const height = menu.offsetHeight;
   const left = Math.max(8, Math.min(rect.right - width, document.documentElement.clientWidth - width - 8));
   const top = rect.bottom + height + 12 <= window.innerHeight
    ? rect.bottom + 4 : Math.max(8, rect.top - height - 4);
   menu.style.left = left + 'px';
   menu.style.top = top + 'px';
   menu.querySelector('button')?.focus({preventScroll: true});
  });
  toggle.className = 'list-control-menu-toggle';
  toggle.title = '更多操作';
  toggle.setAttribute('aria-label', '第 ' + number + ' 条的更多操作');
  toggle.setAttribute('aria-expanded', 'false');
  menu.addEventListener('toggle', event => {
   toggle.setAttribute('aria-expanded', String(event.newState === 'open'));
  });
  const commands = details
   ? [{label: '查看详情', run: () => this.openDetails(item, toggle)}, ...actions]
   : actions;
  for (const action of commands) {
   menu.append(this.button(action.label, () => {
    menu.hidePopover();
    toggle.focus({preventScroll: true});
    action.run(item);
   }));
  }
  host.append(toggle, menu);
  return host;
 }

 table(items, offset) {
  // The first column is the only column that changes between normal and management modes.
  const wrapper = document.createElement('div');
  wrapper.className = 'list-control-table-wrap card';
  const table = document.createElement('table');
  table.className = 'list-control-table';
  table.setAttribute('aria-label', this.options.label);
  const columns = this.options.columns;
  const hasMenu = Boolean(this.options.details || this.options.rowActions?.length);
  const sizing = document.createElement('colgroup');
  for (const width of ['52px', ...columns.map(column => column.width), ...(hasMenu ? ['56px'] : [])]) {
   const column = document.createElement('col');
   if (width) column.style.width = width;
   sizing.append(column);
  }
  table.append(sizing);
  const heading = table.createTHead().insertRow();
  for (const value of [this.managing ? '选择' : '序号', ...columns.map(column => column.label), ...(hasMenu ? ['操作'] : [])]) {
   const cell = document.createElement('th');
   cell.textContent = value;
   cell.scope = 'col';
   heading.append(cell);
  }
  const body = table.createTBody();
  items.forEach((item, index) => {
   const key = this.options.key(item);
   const row = body.insertRow();
   const leading = row.insertCell();
   if (this.managing) {
    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.checked = this.selected.has(key);
    checkbox.disabled = this.deleting;
    checkbox.setAttribute('aria-label', '选择第 ' + (offset + index + 1) + ' 条');
    checkbox.dataset.listFocus = 'row-' + key;
    checkbox.onchange = () => this.changeView(() => {
     if (checkbox.checked) this.selected.add(key);
     else this.selected.delete(key);
    }, checkbox.dataset.listFocus);
    leading.append(checkbox);
   } else {
    leading.textContent = offset + index + 1;
   }
   for (const column of columns) {
    const cell = row.insertCell();
    if (column.render) {
     cell.append(column.render(item, offset + index + 1));
     continue;
    }
    const value = column.value(item);
    if (column.run) {
     const button = this.button(value, () => column.run(item));
     button.className = 'list-control-detail-button';
     cell.append(button);
    } else if (column.details && this.options.details) {
     const button = this.button(value, () => this.openDetails(item, button));
     button.className = 'list-control-detail-button';
     cell.append(button);
    } else {
     cell.textContent = value;
    }
   }
   if (hasMenu) {
    const cell = row.insertCell();
    cell.className = 'list-control-menu-cell';
    cell.append(this.rowMenu(item, offset + index + 1));
   }
  });
  wrapper.append(table);
  return wrapper;
 }

 pager(pages) {
  // Page changes preserve the selection and clamp after deletions.
  const bar = document.createElement('div');
  bar.className = 'list-control-pager project-actions';
  const previous = this.button('上一页', () => this.changeView(() => { this.page--; }, 'previous'), this.page === 0);
  previous.dataset.listFocus = 'previous';
  const next = this.button('下一页', () => this.changeView(() => { this.page++; }, 'next'), this.page >= pages - 1);
  next.dataset.listFocus = 'next';
  const position = document.createElement('span');
  position.className = 'muted';
  position.textContent = (this.page + 1) + ' / ' + pages;
  bar.append(previous, position, next);
  return bar;
 }

 render() {
  // Compose the toolbar, optional form, visible rows and pager.
  const visible = this.visibleItems();
  const size = this.options.pageSize ?? (visible.length || 1);
  const pages = Math.max(1, Math.ceil(visible.length / size));
  this.page = Math.min(Math.max(this.page, 0), pages - 1);
  const offset = this.page * size;
  const toolbar = this.toolbar(visible);
  const parts = toolbar.childElementCount ? [toolbar] : [];
  if (this.options.afterToolbar) parts.push(this.options.afterToolbar);
  if (visible.length || this.options.showEmptyHeader) parts.push(this.table(visible.slice(offset, offset + size), offset));
  else {
   const empty = document.createElement('p');
   empty.className = 'muted';
   empty.textContent = this.items.length ? '没有符合条件的条目。' : this.options.emptyText ?? '暂无条目。';
   parts.push(empty);
  }
  if (pages > 1) parts.push(this.pager(pages));
  this.root.replaceChildren(...parts);
 }

 async deleteSelected() {
  // Update only rows that the backing store confirms were deleted.
  if (this.deleting) return;
  const items = this.visibleItems().filter(item => this.selected.has(this.options.key(item)));
  if (!items.length || this.items.length - items.length < (this.options.minimumRows ?? 0) || !confirm('删除选中的 ' + items.length + ' 条记录？')) return;
  const scope = this.scope;
  this.deleting = true;
  this.render();
  try {
   const removed = new Set(await this.options.onDelete(items));
   if (this.scope === scope) this.setItems(this.items.filter(item => !removed.has(this.options.key(item))));
  } catch (error) {
   this.options.onError?.(error);
  } finally {
   this.deleting = false;
   this.render();
   if (this.scope === scope) this.root.querySelector('[data-list-focus="exit"]')?.focus({preventScroll: true});
  }
 }
}
