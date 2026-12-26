// History comes from the authenticated local brain. A stale search or a partial download must
// never replace the active conversation. Keep images out of the index and request them on open.
export class ChatHistory {
  constructor(ui, app) {
    this.ui = ui;
    this.app = app;
    this.pending = null;
    this.rows = [];
    this.timer = null;
    ui.historyButton.addEventListener('click', () => {
      ui.historySearch.value = '';
      ui.historyDialog.showModal();
      ui.historySearch.focus();
      this.list();
    });
    ui.historySearch.addEventListener('input', () => {
      clearTimeout(this.timer);
      this.timer = setTimeout(() => this.list(), 180);
    });
    ui.historyDialog.addEventListener('close', () => this.cancel());
    ui.historyMore.addEventListener('click', () => this.list(true));
    ui.historyTemporary.addEventListener('click', () => app.newChat({ temporary: true }));
  }

  cancel() {
    clearTimeout(this.timer);
    this.pending = null;
    this.rows = [];
    this.ui.historySearch.disabled = false;
    this.ui.historyList.replaceChildren();
    this.ui.historyMore.hidden = true;
    this.ui.historyStatus.textContent = '';
  }

  close() {
    if (this.ui.historyDialog.open) this.ui.historyDialog.close();
    this.cancel();
  }

  list(more = false) {
    this.request('list', {
      query: this.ui.historySearch.value.trim(),
      offset: more ? this.ui.historyList.children.length : 0,
    });
  }

  request(action, data) {
    if (this.pending && this.pending.action !== 'list') return;
    clearTimeout(this.timer);
    const message = { type: 'history.request', request: crypto.randomUUID(), action, ...data };
    if (this.app.ui.newChat.disabled || !this.app.conn.sendJson(message)) {
      this.cancel();
      this.ui.historyStatus.textContent = 'History is unavailable right now.';
      return;
    }
    this.pending = message;
    this.rows = [];
    this.ui.historyStatus.textContent = 'Loading…';
    this.ui.historyMore.hidden = true;
    this.ui.historySearch.disabled = action !== 'list';
    if (action === 'list' && !data.offset) this.ui.historyList.replaceChildren();
  }

  receive(result) {
    const pending = this.pending;
    if (!pending || pending.request !== result.request) return;
    if (result.action === 'error') {
      this.pending = null;
      this.rows = [];
      this.ui.historySearch.disabled = false;
      this.ui.historyStatus.textContent = result.error;
      return;
    }
    if (result.chat !== pending.chat) return;
    if (pending.action === 'open' && result.action === 'line') {
      this.rows.push(result.line);
      return;
    }
    if (result.action !== pending.action) return;
    this.pending = null;
    this.ui.historySearch.disabled = false;
    this.ui.historyStatus.textContent = '';
    if (result.action === 'list') {
      for (const item of result.items) this.ui.historyList.append(this.row(item));
      this.ui.historyMore.hidden = !result.more;
      if (!this.ui.historyList.children.length) {
        this.ui.historyStatus.textContent = pending.query ? 'No matching chats.' : 'No saved chats yet.';
      }
    } else if (result.action === 'open') {
      const lines = this.rows;
      this.rows = [];
      this.app.newChat({ chat: result.chat, lines });
    } else {
      this.list();
    }
  }

  row(item) {
    const active = item.id === this.app.chatId;
    const li = document.createElement('li');
    const button = (label, run) => {
      const node = document.createElement('button');
      node.type = 'button';
      node.textContent = label;
      node.addEventListener('click', run);
      li.append(node);
      return node;
    };
    const open = button(item.title, () => active ? this.close() : this.request('open', { chat: item.id }));
    const meta = document.createElement('small');
    meta.textContent = [active && 'Current', new Date(item.updated * 1000).toLocaleDateString(),
      item.count + (item.count === 1 ? ' message' : ' messages'), item.pictures && 'Pictures'].filter(Boolean).join(' · ');
    open.append(meta);
    button('Rename', () => {
      const title = window.prompt('Chat title', item.title)?.trim();
      if (title) this.request('rename', { chat: item.id, title: Array.from(title).slice(0, 100).join('') });
    });
    const remove = button('Delete', () => {
      if (!active && window.confirm('Delete “' + item.title + '” and its previews? Files and saved memories are kept.')) {
        this.request('delete', { chat: item.id });
      }
    });
    remove.disabled = active;
    if (active) remove.title = 'Start a new chat before deleting this one';
    return li;
  }
}
