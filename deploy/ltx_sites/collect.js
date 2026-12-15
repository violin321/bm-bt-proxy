async ({site}) => {
  const text = (row, selector) => row.querySelector(selector)?.textContent.trim() || '';
  const pause = () => new Promise(resolve => setTimeout(resolve, 50));
  const rows = [];
  if (site === 'fanza') {
    for (const row of document.querySelectorAll('.magnet-section .magnet-row')) {
      rows.push({button: row.querySelector('.magnet-row__copy'), title: text(row, '.magnet-row__name'),
        size: text(row, '.magnet-row__size'), seeds: text(row, '.magnet-row__seed'),
        tags: [...row.querySelectorAll('.magnet-row__tags .badge')].map(e => e.textContent.trim())});
    }
  } else {
    const hero = document.querySelector('.detail-hero');
    if (!hero) throw new Error('作品尚未加载');
    const picker = hero.querySelector('button.copy-multi');
    if (picker) {
      if (!document.querySelector('.dialog .res-row')) picker.click();
      for (let i = 0; i < 60 && !document.querySelector('.dialog .res-row'); i++) await pause();
      const dialog = document.querySelector('.dialog .res-row')?.closest('.dialog');
      const code = decodeURIComponent(location.pathname.split('/').pop());
      if (!dialog?.innerText.toUpperCase().includes(code.toUpperCase())) throw new Error('资源列表与当前作品不匹配');
      for (const row of dialog.querySelectorAll('.res-row')) {
        rows.push({button: row.querySelector('.copy-act'), title: text(row, '.res-name'), size: text(row, '.size'), tags: []});
      }
    } else {
      const button = hero.querySelector('button.copy-btn');
      if (button) rows.push({button, title: button.title, size: button.innerText, tags: []});
    }
  }
  if (!rows.length) throw new Error('未找到资源列表');
  const clipboard = navigator.clipboard;
  const original = Object.getOwnPropertyDescriptor(clipboard, 'writeText');
  let copied;
  Object.defineProperty(clipboard, 'writeText', {configurable: true, value: async value => { copied = value; }});
  try {
    const items = [];
    for (const {button, ...row} of rows) {
      copied = '';
      button.click();
      for (let i = 0; i < 60 && !copied; i++) await pause();
      if (!copied) throw new Error('复制按钮未返回下载链接');
      items.push({...row, link: copied});
    }
    return items;
  } finally {
    if (original) Object.defineProperty(clipboard, 'writeText', original);
    else delete clipboard.writeText;
  }
}
