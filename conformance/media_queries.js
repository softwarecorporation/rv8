(n, base) => {
    const f = document.createElement('iframe');
    f.width = '100';
    document.body.append(f);
    const w = f.contentWindow,
        make = (px = 150) => w.matchMedia(`(min-width: ${px}px)`);
    const first = make(),
        lists = Array.from({ length: n }, (_, i) => make(base + (i % 50)));
    const silent = make(),
        late = make(),
        direct = make(),
        once = make(),
        removed = make(),
        last = make();
    let events = [],
        active = false,
        start,
        elapsed,
        done = false;
    function record(name, list) {
        return (e) =>
            events.push([name, e.target === list, e.matches, list.matches, e.media === list.media]);
    }
    const added = record('late', late),
        drop = record('removed', removed),
        legacy = record('legacyRemoved', removed);
    removed.addListener(legacy);
    removed.removeListener(legacy);
    removed.onchange = record('cleared', removed);
    removed.onchange = null;
    removed.addEventListener('change', drop);
    first.onchange = (e) => {
        if (!active) return;
        record('onchange', first)(e);
        events.push([
            'silent',
            silent.matches,
            late.matches,
            lists[0].matches,
            lists[n - 1].matches,
        ]);
        late.addEventListener('change', added);
        removed.removeEventListener('change', drop);
        start = performance.now();
    };
    direct.addEventListener('change', record('direct', direct));
    once.addEventListener('change', record('once', once), { once: true });
    last.addListener((e) => {
        elapsed = performance.now() - start;
        record('legacy', last)(e);
        done = true;
    });
    w.onresize = () => {
        if (active) events.push(['resize', w.innerWidth, first.matches, silent.matches]);
    };
    window.verify = () =>
        JSON.stringify([
            w.innerWidth,
            lists.length,
            lists.reduce((s, q) => s + Number(q.matches), 0),
            silent.matches,
            removed.matches,
        ]);
    window.step = (x) => {
        events = [];
        done = false;
        active = true;
        f.width = String(x);
        return JSON.stringify([w.innerWidth, first.matches, events.length]);
    };
    window.poll = () => (done ? JSON.stringify([events, elapsed]) : '');
    return verify();
};
