((depth, mode, reads, count) => {
    const host = document.createElement('div');
    host.hidden = true;
    document.body.appendChild(host);
    const nodes = [window, document, document.documentElement, document.body, host];
    let leaf = host;
    if (mode !== 'light') nodes.push(leaf = host.attachShadow({mode}));
    for (let i = 0; i < depth; i++) {
        leaf = leaf.appendChild(document.createElement('div'));
        nodes.push(leaf);
    }
    nodes.reverse();
    const visible = mode === 'closed' ? nodes.slice(-5) : nodes;
    const target = mode === 'light' ? leaf : host;
    const event = new Event('probe', {bubbles: true, composed: true});
    let calls = 0, checksum = 0, bad = false;
    function verify(e) {
        const inside = e.currentTarget === leaf;
        const expected = inside ? nodes : visible;
        const path = e.composedPath();
        const phase = inside || (e.currentTarget === host && mode !== 'light') ? 2 : 3;
        if (e.target !== (inside ? leaf : target) || e.eventPhase !== phase ||
            path.length !== expected.length || !expected.every((node, i) => path[i] === node)) bad = true;
        calls++;
    }
    function check() {
        calls = 0;
        for (const t of [leaf, host, window]) t.addEventListener('probe', verify);
        leaf.dispatchEvent(event);
        for (const t of [leaf, host, window]) t.removeEventListener('probe', verify);
        if (bad || calls !== 3 || event.target !== target || event.currentTarget !== null ||
            event.eventPhase !== 0 || event.composedPath().length) throw Error('event path');
    }
    function listen(e) {
        calls++;
        if (e.target !== target || e.currentTarget !== window || e.eventPhase !== 3) bad = true;
        for (let j = 0; j < reads; j++) {
            const path = e.composedPath();
            if (path[0] !== visible[0] || path[path.length - 5] !== host || path[path.length - 1] !== window) bad = true;
            checksum += path.length;
        }
    }
    check();
    window.addEventListener('probe', listen);
    for (let i = 0; i < 8; i++) leaf.dispatchEvent(event);
    calls = checksum = 0;
    const start = performance.now();
    for (let i = 0; i < count; i++) leaf.dispatchEvent(event);
    const ms = performance.now() - start;
    window.removeEventListener('probe', listen);
    const result = [calls, checksum, ms];
    check();
    host.remove();
    return JSON.stringify(result);
})
