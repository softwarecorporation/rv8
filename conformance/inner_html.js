((kind, reads) => {
  const root = document.createElement('div');
  const raw = kind === 'script' || kind === 'style';
  const tag = raw ? kind : 'p';
  const plain = 'abc 123 '.repeat(64), special = '&<>"\u00a0';
  const bodies = {
    early: special + plain, late: plain + special, none: plain + 'abcde',
    middle: plain.slice(0, 256) + special + plain.slice(256),
    dense: 'a&<>\u00a0'.repeat(103) + 'ab',
    mixed: 'é漢🚀'.repeat(96) + '\u00a0' + special + 'αβ🚀',
    script: plain + special, style: plain + special,
    unpaired: '\ud800' + plain + special + '\udc00', attrs: special,
  };
  const escape = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/\u00a0/g, '&nbsp;');
  let expected = '';
  for (let i = 0; i < 128; i++) {
    const el = document.createElement(tag);
    root.appendChild(el);
    expected += '<' + tag;
    if (kind === 'attrs') {
      for (const name of ['z', 'a', 'q', 'b', 'data-n', 'd', 'c', 'y', 'x', 'e', 'f', 'g']) {
        const value = i + ' abcdefghijklmnop' + special;
        el.setAttribute(name, value);
        expected += ' ' + name + '="' + escape(value).replace(/"/g, '&quot;') + '"';
      }
    }
    const body = bodies[kind] + i;
    el.textContent = body;
    expected += '>' + (raw ? body : escape(body)) + '</' + tag + '>';
  }
  function check(value) {
    if (value === expected) return;
    let i = 0;
    while (i < value.length && value[i] === expected[i]) i++;
    throw Error(kind + ': incorrect innerHTML at UTF-16 offset ' + i);
  }
  for (let i = 0; i < 5; i++) check(root.innerHTML);
  let sum = 0, value;
  const start = performance.now();
  for (let i = 0; i < reads; i++) {
    value = root.innerHTML;
    sum += value.length + value.charCodeAt(i * 421 % value.length);
  }
  const ms = performance.now() - start;
  check(value);
  for (let i = 0; i < reads; i++) sum -= expected.length + expected.charCodeAt(i * 421 % expected.length);
  if (sum !== 0) throw Error(kind + ': checksum mismatch');

  root.firstChild.firstChild.data = 'changed&<';
  expected = expected.slice(0, expected.indexOf('>') + 1) + (raw ? 'changed&<' : 'changed&amp;&lt;') +
    expected.slice(expected.indexOf('</' + tag + '>'));
  check(root.innerHTML);
  return JSON.stringify([value.length, ms]);
})
