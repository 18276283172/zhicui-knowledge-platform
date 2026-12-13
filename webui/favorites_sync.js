(function () {
  'use strict';
  const byId = id => document.getElementById('favorites-' + id);
  const panel = byId('sync');
  const selected = new Set();
  let state, timer, loading = false, changing = false, page = 1, signature = '';
  const activeStates = new Set(['queued', 'running', 'cancelling']);

  function jobActive() {
    return activeStates.has(state?.job?.status);
  }

  function renderControls() {
    const locked = loading || changing || !state;
    byId('toggle').disabled = locked;
    byId('toggle').textContent = state?.enabled ? '暂停自动同步' : '开启自动同步';
    byId('now').disabled = locked || !state.enabled || state.syncing || jobActive();
    byId('confirm').disabled = locked || state.syncing || jobActive() || !selected.size;
    byId('confirm').textContent = selected.size ? '确认入库（' + selected.size + ' 篇）' : '确认入库';
    byId('prev').disabled = locked || state.page <= 1;
    byId('next').disabled = locked || state.page >= state.pages;
  }

  function renderNotes() {
    const nextSignature = JSON.stringify(state.items);
    if (nextSignature === signature) return;
    signature = nextSignature;
    const visibleIds = new Set(state.items.map(item => item.post_id));
    for (const id of selected) if (!visibleIds.has(id)) selected.delete(id);
    const items = state.items.map(item => {
      const li = document.createElement('li');
      li.className = 'favorites-note';
      const label = document.createElement('label');
      const check = document.createElement('input');
      check.type = 'checkbox';
      check.checked = selected.has(item.post_id);
      check.addEventListener('change', () => {
        if (check.checked && selected.size >= state.max_batch) {
          check.checked = false;
          byId('status').textContent = '每次最多确认 ' + state.max_batch + ' 篇。';
          return;
        }
        if (check.checked) selected.add(item.post_id);
        else selected.delete(item.post_id);
        renderControls();
      });
      const text = document.createElement('span');
      text.textContent = item.title;
      if (item.author_name) {
        const author = document.createElement('small');
        author.textContent = item.author_name;
        text.append(author);
      }
      label.append(check, text);
      const link = document.createElement('a');
      link.textContent = '查看原文';
      link.href = item.url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      li.append(label, link);
      return li;
    });
    byId('list').replaceChildren(...items);
  }

  function render(data) {
    state = data;
    page = data.page;
    const synced = data.last_success ? ' 最近同步 ' + new Date(data.last_success * 1000).toLocaleString() + '。' : '';
    const status = data.enabled
      ? (data.syncing ? '正在读取你的小红书收藏…' : data.sync_error || '自动同步已开启。')
      : '自动同步未开启。';
    byId('status').textContent = status + synced;
    byId('status').classList.toggle('error', !!data.sync_error && !data.syncing);
    byId('pending').textContent = '待确认收藏（' + data.total + '）';
    byId('empty').hidden = data.total > 0;
    byId('review').hidden = !data.total;
    byId('pagination').hidden = data.pages <= 1;
    byId('page').textContent = '第 ' + page + ' / ' + data.pages + ' 页';
    byId('job').hidden = !data.job;
    if (data.job) {
      const labels = {
        queued: '等待入库', running: '正在整理并入库', cancelling: '正在取消',
        completed: '入库完成', partial: '部分完成', failed: '入库未完成', cancelled: '已取消'
      };
      byId('job-status').textContent = (labels[data.job.status] || '') + '，已入库 ' + data.job.saved + ' / ' + data.job.count + ' 篇。'
        + (data.job.failure ? ' ' + data.job.failure : '');
    }
    renderNotes();
    renderControls();
  }

  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(refresh, state?.syncing || jobActive() ? 2500 : 10000);
  }

  async function refresh() {
    if (loading || changing || document.hidden) {
      schedule();
      return;
    }
    loading = true;
    renderControls();
    try {
      render(await requestJson('/api/favorites?page=' + page, {}, 55000));
    } catch (error) {
      byId('status').textContent = error.message;
    } finally {
      loading = false;
      renderControls();
      schedule();
    }
  }

  async function action(path, body) {
    if (changing || loading || !state) return;
    changing = true;
    clearTimeout(timer);
    renderControls();
    let failure = '';
    try {
      await requestJson('/api/favorites/' + path, {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
      }, 15000);
      if (path === 'confirm') {
        selected.clear();
        signature = '';
      }
    } catch (error) {
      failure = error.message;
    } finally {
      changing = false;
      await refresh();
      if (failure) byId('status').textContent = failure;
    }
  }

  function changePage(offset) {
    selected.clear();
    signature = '';
    page += offset;
    refresh();
  }

  document.addEventListener('zhicui-ready', event => {
    const personal = event.detail.workspace.kind === 'personal';
    panel.dataset.personal = String(personal);
    panel.hidden = !personal || document.querySelector('[data-mode="local"][aria-pressed="true"]') !== null;
    if (!personal) return;
    byId('toggle').onclick = () => action('settings', {enabled: !state.enabled});
    byId('now').onclick = () => action('sync', {});
    byId('confirm').onclick = () => action('confirm', {selected_ids: Array.from(selected)});
    byId('prev').onclick = () => changePage(-1);
    byId('next').onclick = () => changePage(1);
    byId('job-details').onclick = () => {
      switchTab('tasks');
      openTaskDetail(state.job.id);
    };
    document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
    refresh();
  }, {once: true});
}());
