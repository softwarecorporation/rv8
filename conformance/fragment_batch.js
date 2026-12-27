function moveFragments(mode, n, batches) {
  const jobs = [],
    rep = ['replace', 'old', 'plainReplace'].includes(mode)
  for (let k = 0; k < batches; k++) {
    const f = document.createDocumentFragment(),
      d = document.createElement('div'),
      nodes = [],
      old = [],
      ranges = []
    for (let i = 0; i < n; i++) {
      nodes.push(f.appendChild(document.createElement('i')))
      if (rep) old.push(d.appendChild(document.createElement('b')))
    }
    if (!mode.startsWith('plain'))
      for (const x of mode === 'old' ? old : nodes) {
        const r = document.createRange()
        r.selectNodeContents(mode === 'parent' ? f : x)
        ranges.push(r)
      }
    jobs.push({ d, f, nodes, old, ranges })
  }
  window.held = jobs
  const a = performance.now()
  if (rep) {
    for (const j of jobs) j.d.replaceChildren(j.f)
  } else {
    for (const j of jobs) j.d.appendChild(j.f)
  }
  const ms = performance.now() - a
  let moved = 0,
    checked = 0
  for (const { d, f, nodes, old, ranges } of jobs) {
    if (f.firstChild || f.lastChild || d.firstChild !== nodes[0] || d.lastChild !== nodes[n - 1])
      throw Error('ends')
    for (let i = 0; i < n; i++) {
      const x = nodes[i]
      if (
        x.parentNode !== d ||
        x.previousSibling !== (nodes[i - 1] || null) ||
        x.nextSibling !== (nodes[i + 1] || null)
      )
        throw Error('order')
      if (rep && (old[i].parentNode || old[i].previousSibling || old[i].nextSibling))
        throw Error('detachment')
      moved++
    }
    const p = mode === 'old' ? d : f
    for (const r of ranges) {
      if (
        r.startContainer !== p ||
        r.endContainer !== p ||
        r.startOffset !== 0 ||
        r.endOffset !== 0
      )
        throw Error('range')
      checked++
    }
  }
  return JSON.stringify([ms, moved, checked])
}
