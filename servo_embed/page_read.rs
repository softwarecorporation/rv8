//! A structured read of what a page draws.
//!
//! The read comes from a script that runs in the page. It walks the elements
//! and reports each one that has a role, with its name and its rectangle.

use serde::Deserialize;

/// The script. It must be evaluated as `(SCRIPT)(<viewport width>, <viewport
/// height>)`, each in CSS pixels, and it answers with a JSON string that
/// [`parse`] reads.
pub const SCRIPT: &str = r#"function (width, height) {
  // The largest number of items one read returns.
  var MAX = 500;
  var BUTTON_TYPES = { button: true, submit: true, reset: true, image: true };
  var TEXT_TYPES = { text: true, search: true, email: true, tel: true, url: true,
    password: true, number: true };

  function clean(text) {
    return String(text || '').replace(/\s+/g, ' ').trim();
  }

  function roleOf(element, tag) {
    var role = element.getAttribute('role');
    if (role) return String(role).trim().toLowerCase().toWellFormed();
    if (tag === 'nav') return 'navigation';
    if (tag === 'main') return 'main';
    if (tag === 'dialog') return 'dialog';
    if (tag === 'a') return element.hasAttribute('href') ? 'link' : '';
    if (tag === 'button') return 'button';
    if (tag === 'output') return 'status';
    if (tag === 'progress') return 'progressbar';
    if (tag === 'meter') return 'meter';
    if (tag === 'fieldset') return 'group';
    if (tag === 'summary' && element.matches('details > summary:first-of-type')) return 'button';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'select') return element.multiple || element.size > 1 ? 'listbox' : 'combobox';
    if (tag === 'img') return 'img';
    if (/^h[1-6]$/.test(tag)) return 'heading';
    if (tag === 'input') {
      var type = element.type;
      if (BUTTON_TYPES[type]) return 'button';
      if (type === 'checkbox') return 'checkbox';
      if (type === 'radio') return 'radio';
      if (type === 'range') return 'slider';
      if (TEXT_TYPES[type]) {
        if (element.list) return 'combobox';
        if (type === 'number') return 'spinbutton';
        return type === 'search' ? 'searchbox' : 'textbox';
      }
    }
    return '';
  }

  // A noneditable island can still hold part of the editor's value.
  function editor(node) {
    return /^(?:true|plaintext-only)?$/i.test(node.getAttribute('contenteditable')) ||
      /^(textbox|searchbox)$/i.test((node.getAttribute('role') || '').trim());
  }

  function insideEditor(node) {
    if (document.designMode === 'on') return true;
    var remaining = 128;
    while (node && node.nodeType === 1) {
      if (!remaining-- || node.tagName === 'TEXTAREA' || editor(node)) return true;
      node = node.assignedSlot || node.parentNode;
      if (node && node.nodeType === 11) node = node.host;
    }
    return false;
  }

  function customChoice(tag, role) {
    return (role === 'checkbox' || role === 'radio') && /^(div|li|span)$/.test(tag);
  }

  function nameOf(element, tag, role) {
    if (role === 'grid' || role === 'table')
      return labelName(element, false, role) || truncate(clean((element.getAttribute('aria-label') || '').slice(0, 512)));
    if ((role === 'textbox' || role === 'searchbox' ||
         (role === 'combobox' && tag === 'input' && element.list)) &&
        (tag === 'textarea' || (tag === 'input' && (element.type === 'text' || element.type === 'search')))) {
      var fieldName = labelName(element, true);
      if (fieldName) return fieldName;
    }
    if (role === 'slider' || role === 'spinbutton') {
      var label = labelName(element, tag === 'input' && (element.type === 'range' || element.type === 'number'));
      if (label) return label;
    }
    if (customChoice(tag, role))
      return labelName(element, false) || truncate(clean((element.getAttribute('aria-label') || '').slice(0, 512))) || null;
    if ((role === 'option' || role === 'treeitem') && /^(div|li|span)$/.test(tag))
      return labelName(element, false) || clean(element.getAttribute('aria-label')) || null;
    // Name choices by their labels, never their values.
    if (tag === 'select' || (tag === 'input' && (element.type === 'radio' || element.type === 'checkbox')))
      return labelName(element, true);
    var name = clean(element.getAttribute('aria-label'));
    if (name) return name;
    // A native gauge's children are fallback content, not the displayed label.
    if (tag === 'progress' || tag === 'meter') return '';
    if (tag === 'img') return clean(element.getAttribute('alt'));
    if (tag === 'input') {
      var type = element.type;
      if (type === 'image') {
        return clean(element.getAttribute('alt')) || clean(element.getAttribute('value')) ||
          clean(element.getAttribute('title')) || 'Submit';
      }
      if (BUTTON_TYPES[type]) {
        var value = element.getAttribute('value');
        if (value !== null) return clean(value);
        return type === 'submit' ? 'Submit' : type === 'reset' ? 'Reset' : '';
      }
      return clean(element.getAttribute('placeholder'));
    }
    // textContent on a textarea is its initial value, not a label.
    if (tag === 'textarea') return clean(element.getAttribute('placeholder'));
    return null;
  }

  function svgActionName(element, svg) {
    // Only a direct title names the icon. Leave text-bearing drawings on the old path.
    var name = '', left = 32, label = {text: ''};
    if (!svg.closest('[aria-hidden="true" i],[hidden]') &&
        !/^(none|presentation)$/i.test(clean(svg.getAttribute('role'))) &&
        visibleBox(svg, branch.length)) {
      var title, pending = [svg];
      while (pending.length) {
        var parent = pending.pop();
        for (var child = parent.firstElementChild; child; child = child.nextElementSibling) {
          if (!left-- || child.localName === 'text' || child.localName === 'foreignObject') return;
          if (parent === svg && child.localName === 'title' && !title) title = child;
          if (child.firstElementChild) pending.push(child);
        }
      }
      name = (svg.hasAttribute('aria-labelledby') && labelName(svg, false)) ||
        clean((svg.getAttribute('aria-label') || '').slice(0, 512));
      if (!name && title && !title.matches('[aria-hidden="true" i],[hidden]')) {
        for (var part = title.firstChild; part; part = part.nextSibling) {
          if (!left-- || part.nodeType === 1) return;
          if (part.nodeType === 3) appendText(label, part);
        }
        name = label.text;
        label.text = '';
      }
    }
    for (var node = element.firstChild; node; node = node.nextSibling) {
      if (!left--) break;
      if (node === svg) label.text = clean(label.text + ' ' + name) + ' ';
      else if (node.nodeType === 3) appendText(label, node);
    }
    return truncate(label.text.trim());
  }

  function textName(element, tag, item, raw) {
    var link = tag === 'a' && item.role === 'link' && element.hasAttribute('href');
    if (link || item.role === 'tab' || ((tag === 'button' || tag === 'summary') && item.role === 'button')) {
      var svg = element.firstElementChild;
      if (svg && svg.localName === 'svg' && !svg.nextElementSibling) {
        var name = svgActionName(element, svg);
        if (name !== undefined) return name;
      }
    }
    if (raw === undefined) raw = element.textContent;
    // Skip normalizing the tail only if the prefix also settles whether
    // the 200th UTF-16 unit starts a surrogate pair.
    var text = raw && raw.length > 256 ? clean(raw.slice(0, 256)) : '';
    if (text.length <= 200) text = clean(raw);
    if (!text && (link || item.role === 'button' || tag === 'button' || tag === 'summary')) {
      var image = element.firstElementChild;
      if (image && image.tagName === 'IMG' && !image.nextElementSibling &&
          clean(image.getAttribute('aria-hidden')).toLowerCase() !== 'true') {
        if (link) {
          // The sole image is last only if it passed READ's geometry and clipping checks.
          var last = items[items.length - 1];
          if (last.role === 'img' && last.path === item.path + '/img:1' &&
              !image.closest('[aria-hidden="true" i],[hidden]')) text = last.name;
        } else if (Element.prototype.checkVisibility.call(image, {visibilityProperty: true})) {
          text = nameOf(image, 'img');
        }
      }
    }
    return truncate(text);
  }

  function truncate(text) {
    return text.slice(0, text.codePointAt(199) > 0xffff ? 199 : 200);
  }

  function commandGroup(role) {
    return role === 'toolbar' || role === 'menu' || role === 'menubar';
  }

  // Only direct text: a wrapping label can also contain the changing value.
  function labelName(element, nativeLabels, role) {
    var refs = element.getAttribute('aria-labelledby') || '';
    if (refs.length > 512) return '';
    var ids = refs.match(/[^ \t\n\f\r]+/g) || [];
    if (ids.length > 8) return '';
    var labels = [], text = '', left = 32;
    for (var id of ids) {
      var ref = element.getRootNode().getElementById(id);
      if (ref && !labels.includes(ref)) labels.push(ref);
    }
    if (!labels.length) {
      if (!nativeLabels) return '';
      var name = clean((element.getAttribute('aria-label') || '').slice(0, 512));
      if (name) return truncate(name);
      labels = element.labels;
    }
    var landmark = role === 'navigation' || role === 'main';
    var dialog = role === 'dialog' || role === 'alertdialog';
    var tabRole = role === 'tab' || role === 'tablist' || role === 'tabpanel';
    for (var i = 0; i < 8 && left && text.length <= 200; ++i) {
      var label = labels?.[i];
      if (!label) break;
      if (commandGroup(role) && (label === element || Element.prototype.matches.call(label,
          'form,[role~="toolbar" i],[role~="menu" i],[role~="menubar" i],' +
          'a[href],[role~="button" i],[role~="link" i],' +
          '[role~="menuitem" i],[role~="menuitemcheckbox" i],[role~="menuitemradio" i]'))) continue;
      if (landmark && (label === element || Element.prototype.matches.call(label,
          'nav,main,[role~="navigation" i],[role~="main" i]'))) continue;
      if (dialog && Element.prototype.matches.call(label,
          'dialog,[role~="dialog" i],[role~="alertdialog" i],form')) continue;
      if ((role === 'grid' || role === 'table') &&
          (Element.prototype.matches.call(label, 'form,table,[role~="grid" i],[role~="table" i]') ||
           Element.prototype.closest.call(label, 'tr,td,th,[role~="rowgroup" i],[role~="row" i],' +
             '[role~="cell" i],[role~="gridcell" i],[role~="columnheader" i],[role~="rowheader" i]'))) continue;
      var tab = role === 'tabpanel' && tabs?.get(label);
      if (tabRole && !tab && (label === element || Element.prototype.matches.call(label,
          '[role~="tab" i],[role~="tablist" i],[role~="tabpanel" i]'))) continue;
      if (label.shadowRoot || Element.prototype.closest.call(label,
          (tab && label.tagName === 'BUTTON' ? '' : 'button,') +
          'output,input,textarea,select,datalist,option,progress,meter,slot,script,style,' +
          '[hidden],[aria-hidden="true" i],[role~="textbox" i],[role~="searchbox" i]') ||
          insideEditor(label) ||
          !Element.prototype.checkVisibility.call(label, {visibilityProperty: true}) ||
          getComputedStyle(label).contentVisibility === 'hidden') continue;
      if (tab) {
        text += ' ' + tab.name;
        continue;
      }
      // Heading text split by comments still forms one word. Separate IDREFs.
      if (!nativeLabels) text += ' ';
      for (var node = label.firstChild; node && left; node = node.nextSibling) {
        --left;
        if (node.nodeType === 3) text += (nativeLabels ? ' ' : '') + node.nodeValue.slice(0, 256);
      }
    }
    return truncate(clean(text));
  }

  var items = [];
  var deferred = [];
  var tabs, panels = [];
  var labelNodesLeft = 256;
  var branch = [];
  var paths = [''];
  var positions = [];
  var hosts, checked, projected;

  // paths covers the prefix of the active branch already needed by visible
  // items. Each missing level advances to a new child, counting hidden siblings.
  function pathOf() {
    for (var i = paths.length; i < branch.length; ++i) {
      var node = branch[i];
      if (node.nodeType === 11) {
        paths.push((i === 1 ? '' : paths[i - 1] + '/') + '#shadow-root');
        continue;
      }
      // Slots can present siblings in reverse order. Keep each ordinal as
      // the host cursor passes it, but never scan past the last node needed.
      var origin = projected?.get(node);
      var depth = origin ?? i - 1;
      var parent = branch[depth];
      var cursor = positions[depth];
      if (!cursor) {
        cursor = { last: null, counts: Object.create(null) };
        if (origin !== undefined) cursor.ordinals = new WeakMap();
        positions[depth] = cursor;
      }
      var ordinal = cursor.ordinals && cursor.ordinals.get(node);
      var name = ordinal && node.tagName;
      while (!ordinal) {
        cursor.last = cursor.last ? cursor.last.nextElementSibling : parent.firstElementChild;
        if (!cursor.last) throw Error('Page changed during read');
        name = cursor.last.tagName;
        cursor.counts[name] = (cursor.counts[name] || 0) + 1;
        if (cursor.ordinals) cursor.ordinals.set(cursor.last, cursor.counts[name]);
        if (cursor.last === node) ordinal = cursor.counts[name];
      }
      var prefix = depth ? paths[depth] + '/' : '';
      paths.push(prefix + name.toLowerCase() + ':' + ordinal);
    }
    return paths[paths.length - 1];
  }

  // Cache the accumulated clip only along the active branch. null means no
  // clip; false keeps legacy geometry where DOM ancestry is insufficient.
  var clips = [];
  function transformed(s) {
    return s.transform !== 'none' || (s.scale && s.scale !== 'none') ||
        (s.rotate && s.rotate !== 'none');
  }

  function childClip(parent, node) {
    if (parent === false || node.nodeType !== 1 || node.assignedSlot) return false;
    var s = getComputedStyle(node);
    if (s.position === 'absolute' || s.position === 'fixed' || transformed(s)) return false;
    // The walk starts at body. Check html once, without treating propagated
    // overflow on either element as a local scrollport.
    if (node === branch[0]) return transformed(getComputedStyle(document.documentElement)) ? false : null;
    var cx = s.overflowX !== 'visible', cy = s.overflowY !== 'visible';
    if ((!cx && !cy) || s.display === 'inline' || s.display === 'contents') return parent;
    var r = node.getBoundingClientRect();
    var l = r.left + node.clientLeft, t = r.top + node.clientTop;
    return {
      left: Math.max(parent ? parent.left : -Infinity, cx ? l : -Infinity),
      top: Math.max(parent ? parent.top : -Infinity, cy ? t : -Infinity),
      right: Math.min(parent ? parent.right : Infinity, cx ? l + node.clientWidth : Infinity),
      bottom: Math.min(parent ? parent.bottom : Infinity, cy ? t + node.clientHeight : Infinity)
    };
  }

  function visibleBox(element, depth) {
    var rect = element.getBoundingClientRect();
    // DOMRect fields cross into the engine. Read each at most once and
    // reject empty or below-viewport boxes before fetching the rest.
    var w = rect.width;
    if (!(w >= 1)) return;
    var y = rect.top;
    if (!(y < height)) return;
    var h = rect.height;
    if (!(h >= 1 && y + h > 0)) return;
    var x = rect.left;
    if (!(x < width && x + w > 0)) return;
    // Descendants can override inherited visibility, so check each box.
    if (!Element.prototype.checkVisibility.call(element, {visibilityProperty: true})) return;
    for (var i = clips.length; i < depth; ++i)
      clips.push(childClip(clips[i - 1], branch[i]));
    var clip = clips[clips.length - 1];
    if (clip && (x < clip.left || y < clip.top || x + w > clip.right || y + h > clip.bottom) &&
        !element.assignedSlot && /^(static|relative)$/.test(getComputedStyle(element).position)) {
      var right = Math.min(x + w, clip.right), bottom = Math.min(y + h, clip.bottom);
      x = Math.max(x, clip.left);
      y = Math.max(y, clip.top);
      w = right - x;
      h = bottom - y;
      if (!(w >= 1 && h >= 1)) return;
    }
    return {x, y, width: w, height: h};
  }

  function menuItem(tag, role) {
    return (role === 'menuitem' || role === 'menuitemcheckbox' || role === 'menuitemradio') &&
      /^(div|li|span|button|a)$/.test(tag);
  }

  function customHeading(tag, role) {
    return role === 'heading' && /^(div|li|span|p|section)$/.test(tag);
  }

  function addItem(element, tag, role, settings) {
    var landmark = role === 'navigation' || role === 'main';
    var container = settings || commandGroup(role) || role === 'dialog' || role === 'alertdialog';
    var result = (tag === 'output' && role === 'status') ||
      (tag === 'progress' && role === 'progressbar') || (tag === 'meter' && role === 'meter');
    var heading = role === 'heading' && (/^h[1-6]$/.test(tag) || customHeading(tag, role));
    var action = (role === 'button' && (tag === 'summary' || tag === 'button' ||
      (tag === 'input' && BUTTON_TYPES[element.type]))) ||
      (role === 'link' && tag === 'a' && element.hasAttribute('href')) ||
      (role === 'switch' && /^(div|span|button)$/.test(tag)) || menuItem(tag, role);
    var defer = landmark || result || container || customHeading(tag, role);
    if (defer && items.length + deferred.length >= MAX) return;
    if (container && (Element.prototype.closest.call(element, 'dialog:not([open]),[hidden],[aria-hidden="true" i]') ||
        getComputedStyle(element).contentVisibility === 'hidden')) return;
    if (result && (insideEditor(element) || element.closest('[hidden], [aria-hidden="true" i]'))) return;
    if (heading && element.closest('[aria-hidden="true" i]')) return;
    var box = visibleBox(element, branch.length - 1);
    if (!box) return;
    var tabRole = role === 'tab' || role === 'tablist' || role === 'tabpanel';
    var referenced = (heading || action || landmark || container || (tabRole && role !== 'tabpanel')) &&
      element.hasAttribute('aria-labelledby') && labelName(element, false, role);
    if ((tabRole || container) && !referenced) {
      referenced = truncate(clean((element.getAttribute('aria-label') || '').slice(0, 512)));
      if (!referenced && role === 'tab' && !/^(input|textarea|select|output|progress|meter|option|datalist)$/.test(tag))
        referenced = null;
    }
    var item = {
      role: role,
      // The host decodes JSON strings into UTF-8, including page-supplied labels.
      name: result ? labelName(element, true).toWellFormed() :
        (tabRole || container) ? referenced?.toWellFormed() :
        (referenced || (landmark ? clean(element.getAttribute('aria-label')) : nameOf(element, tag, role)))?.toWellFormed(),
      tag: tag,
      ...box,
      path: pathOf()
    };
    if (role === 'tab') (tabs ??= new WeakMap()).set(element, item);
    if (role === 'tabpanel' && element.hasAttribute('aria-labelledby')) panels.push({element, item});
    // Deferred items should not displace controls at the read limit.
    if (defer) deferred.push({index: items.length + deferred.length, item: item});
    else items.push(item);
    return item;
  }

  function appendText(collector, node) {
    if (collector.text.length <= 200)
      collector.text = (collector.text + node.nodeValue).replace(/\s+/g, ' ').trimStart().slice(0, 201);
  }

  function visit(element, shadow, naming, scan, collector, parentGroup) {
    if (scan && checked?.has(element)) return checked.get(element);
    branch.push(element);
    var sensitive = false;
    if (!shadow) {
      var tag = element.tagName.toLowerCase();
      sensitive = naming && (tag === 'textarea' || tag === 'datalist' || tag === 'option' ||
          tag === 'progress' || tag === 'meter' || tag === 'output' || editor(element));
      var role = !scan && roleOf(element, tag);
      var range = role && /^(progressbar|meter|slider|spinbutton|scrollbar)$/.test(role);
      if (naming && range && element.firstElementChild) sensitive = true;
      var settings = (role === 'group' || role === 'radiogroup') && /^(div|li|span)$/.test(tag);
      var item = role && items.length < MAX && addItem(element, tag, role, settings);
      var title = settings && item && !item.name && !element.shadowRoot ? {count: 0} : null;
      var group = item && tag === 'fieldset' && item.name === undefined;
      if (group) item.name = '';
      if (item && item.name === undefined) naming = true;
      // Both the disclosure and its ancestors would copy the collapsed body.
      if (naming && tag === 'details' && !element.hasAttribute('open')) sensitive = true;
    }
    var root = !shadow && element.shadowRoot;
    var host = root && root.nodeType === 11;
    // A text node suppresses fallback too. Let forwarded slots resolve their
    // own assignments so their DOM paths and fallback stay intact.
    var assigned = !scan && tag === 'slot' && items.length < MAX && element instanceof HTMLSlotElement
        ? HTMLSlotElement.prototype.assignedNodes.call(element) : null;
    // Names use DOM textContent, including unassigned children and replaced
    // fallback. Check that text separately without emitting it as controls.
    var checkOnly = scan || host || !!assigned?.length;
    // A nested list describes its own rows, not the enclosing item's label.
    if ((collector?.row || collector?.outer?.row) && (tag === 'ol' || tag === 'ul' || role === 'list')) collector = null;
    var row = tag === 'li' && role === 'listitem';
    // A submenu names its own commands, not the item that opens it.
    if (role === 'menu' && collector?.menu) collector = collector.outer;
    // A child group names its own files, not the enclosing folder.
    if (role === 'group' && collector?.tree) collector = collector.outer;
    // Only finish the last item's own name. Ancestors must still stop at MAX.
    var finish = items.length === MAX && (item ? item.name === undefined || group : naming);
    if (finish && host) sensitive = true;
    var heading = item && role === 'heading' && (/^h[1-6]$/.test(tag) || customHeading(tag, role));
    var option = customChoice(tag, role) || (role === 'option' && /^(div|li|span)$/.test(tag));
    var toggle = role === 'switch' && /^(div|span|button)$/.test(tag);
    var menu = item && menuItem(tag, role);
    var tree = role === 'treeitem' && /^(div|li|span)$/.test(tag);
    var collectName = item && item.name === undefined && (row || range || heading || option || toggle || menu || tree);
    var nested = finish && item && !group && element.firstElementChild;
    var visibleText = nested || (item && (role === 'tab' || (tag === 'summary' && role === 'button')) &&
      item.name === undefined && element.firstElementChild);
    if (collectName || visibleText) collector = {
      row: row, text: '', heading: heading, menu: menu, tree: tree,
      outer: (heading && !collector?.heading) || role === 'tab' || option || toggle || menu || tree ? collector : null
    };
    if (collector && (checkOnly || sensitive || element.hasAttribute('hidden') ||
        clean(element.getAttribute('aria-hidden')).toLowerCase() === 'true')) collector = null;
    // A contents wrapper has no box. A hidden box suppresses its own text,
    // but descendants can override visibility.
    var directText = true;
    if (collector) {
      var style = getComputedStyle(element);
      if (style.display !== 'contents' && (!Element.prototype.checkVisibility.call(element) ||
          (style.display !== 'inline' && style.contentVisibility === 'hidden'))) collector = null;
      directText = style.visibility === 'visible';
      // Keep the enclosing row or legend on its original visible-text path.
      if ((collector?.heading || collector?.tree) && directText && (tag === 'button' || tag === 'a')) {
        var labelText = clean((element.getAttribute('aria-label') || '').slice(0, 512));
        if (labelText) {
          collector.text = (clean(collector.text + ' ' + labelText) + ' ').slice(0, 201);
          collector = collector.outer;
        }
      }
    }
    for (var child = collector ? element.firstChild : element.firstElementChild; child && (items.length < MAX || finish);
         child = collector ? child.nextSibling : child.nextElementSibling) {
      if (finish && (sensitive || labelNodesLeft-- <= 0)) break;
      if (checkOnly && (!naming || sensitive)) break;
      if (collector && child.nodeType !== 1) {
        if (directText && child.nodeType === 3) {
          for (var targetText = collector; targetText; targetText = targetText.outer) appendText(targetText, child);
        }
        continue;
      }
      if (finish && group && child.tagName !== 'LEGEND') continue;
      if (group && child.tagName === 'LEGEND') {
        group = false;
        var label = insideEditor(child) ? null : {text: ''};
        if (visit(child, false, true, checkOnly, label)) sensitive = true;
        else if (label && (items.length < MAX || finish)) item.name = truncate(label.text.trim()).toWellFormed();
        if (finish) break;
      } else if (visit(child, false, naming && !sensitive, checkOnly, collector, title)) sensitive = true;
    }
    // A truncated walk cannot tell whether another heading follows.
    if (title && !child && title.count === 1) item.name = title.name;
    if (host) {
      if (naming && !sensitive) {
        for (var node = element.firstChild; node; node = node.nextSibling) {
          var slot = node.assignedSlot;
          if (slot && insideEditor(slot)) {
            sensitive = true;
            break;
          }
        }
      }
      if (!scan && items.length < MAX) {
        (hosts ??= new WeakMap()).set(element, branch.length - 1);
        visit(root, true, false);
      }
    } else if (assigned) {
      for (var j = 0; j < assigned.length && items.length < MAX; ++j) {
        var target = assigned[j];
        if (target.nodeType !== 1) continue;
        (projected ??= new WeakMap()).set(target, hosts.get(target.parentNode));
        visit(target, false, false);
      }
    }
    // textContent includes drafts, hidden suggestions and unshown select options.
    if (child && items.length >= MAX) sensitive = true;
    if (scan) (checked ??= new WeakMap()).set(element, sensitive);
    if (item && item.name === undefined)
      item.name = sensitive || insideEditor(element) ? '' :
        (collectName ? truncate(collector?.text.trim() || '') :
          textName(element, tag, item, visibleText ? collector?.text || '' : undefined)).toWellFormed();
    if (parentGroup && heading && /^h[1-6]$/.test(tag) && !element.closest('[hidden]') && !insideEditor(element)) {
      parentGroup.count++;
      parentGroup.name = item.name;
    }
    if (positions.length === branch.length) {
      // Page getters can reparent a group after we've reused its path.
      var origin = projected?.get(element);
      if (!shadow && branch.length > 1 && element.parentNode !== branch[origin ?? branch.length - 2])
        throw Error('Page changed during read');
      positions.pop();
    }
    if (paths.length === branch.length) paths.pop();
    if (clips.length === branch.length) clips.pop();
    branch.pop();
    // The bounded label does not authorize an ancestor's raw textContent.
    return sensitive || !!nested;
  }

  visit(document.body);
  // Resolve panels after their tabs, in either DOM order, without following IDREF chains.
  for (var panel of panels) {
    var name = labelName(panel.element, false, 'tabpanel');
    if (name) panel.item.name = name.toWellFormed();
  }
  for (var entry of deferred) {
    if (items.length === MAX) break;
    items.splice(entry.index, 0, entry.item);
  }
  return JSON.stringify({ title: document.title.toWellFormed(), elements: items });
}"#;

/// One control or piece of text that a page draws.
#[derive(Clone, Debug, PartialEq, serde::Serialize)]
pub struct PageItem {
    /// `link`, `button`, `textbox`, `searchbox`, `checkbox`, `radio`, `combobox`, `listbox`,
    /// `heading`, `group`, `navigation`, `main`, `status`, `progressbar`, `meter`, `slider`, `spinbutton`,
    /// `img`, `dialog`, or the element's `role` attribute.
    pub role: String,
    /// What a person can read as the element's name: its `aria-label`, else
    /// the text of an input button or the placeholder of another input, else
    /// a textarea's placeholder, the `alt` text of an image, else text outside editors.
    /// After `aria-label`, image inputs use `alt`, `value`, `title`, then "Submit".
    /// Submit and reset inputs default to "Submit" and "Reset" only when `value` is absent.
    /// An unnamed button, summary or native link with a single visible image uses the image's name.
    /// Buttons, summaries, native links and tabs can also use a sole visible SVG icon's label or direct title.
    /// A fieldset without an aria-label uses its first direct legend's visible text.
    /// An `li` with role `listitem` skips hidden text and nested lists in its fallback name.
    /// Native progress bars, meters, output statuses, selects, radios and checkboxes use
    /// direct visible aria-labelledby text, aria-label or native label text, never their value.
    /// Sliders and spinbuttons prefer visible aria-labelledby text, then aria-label.
    /// Native range and number inputs also use associated labels before placeholders.
    /// Textareas and text/search inputs with textbox or searchbox roles, and
    /// text/search inputs acting as datalist comboboxes, prefer direct
    /// visible aria-labelledby text, then aria-label, associated labels and placeholder.
    /// ARIA textboxes and searchboxes never supply their contents as fallback names.
    /// Native headings, headings on div, li, span, p or section, disclosure summaries,
    /// buttons and links prefer direct visible aria-labelledby text over aria-label
    /// and their usual fallback names.
    /// Tabs, tablists and tabpanels prefer visible aria-labelledby text, then aria-label.
    /// Panels can use a reported tab's name. Only tabs fall back to their contents.
    /// Switches on div, span and button prefer visible references, then aria-label,
    /// then their visible contents.
    /// Menu items (including checkbox and radio items) on div, li, span, button and a
    /// use the same priority, excluding nested menus from their visible contents.
    /// Menus, menubars and toolbars use visible references or aria-label, never their commands.
    /// Treeitems on div, li and span follow that priority, excluding nested groups.
    /// ARIA options, checkboxes, radios, groups and radiogroups on div, li and span prefer visible
    /// references, then aria-label. Groups fall back only to a unique direct visible native
    /// heading. Options, checkboxes and radios fall back to visible text.
    /// Navigation and main landmarks prefer direct visible aria-labelledby text from
    /// non-landmarks, then aria-label. Their contents are not a fallback name.
    /// Dialogs and alertdialogs use direct visible non-dialog label text, then aria-label.
    /// Explicit grids and tables use direct visible label text outside rows and cells,
    /// then aria-label. Their contents are not a fallback name.
    pub name: String,
    /// The tag name, in lower case.
    pub tag: String,
    /// In CSS pixels, from the top left of the viewport.
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
    /// The element's place in the page, such as `div:1/a:2` or `div:1/#shadow-root/a:1`.
    pub path: String,
}

/// What a page draws at one moment.
#[derive(Clone, Debug, PartialEq, serde::Serialize)]
pub struct PageRead {
    pub title: String,
    /// The viewport, in CSS pixels.
    pub width: u32,
    pub height: u32,
    pub items: Vec<PageItem>,
}

#[derive(Deserialize)]
struct RawRead {
    #[serde(default)]
    title: String,
    elements: Vec<RawItem>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct RawItem {
    role: String,
    #[serde(default)]
    name: String,
    tag: String,
    x: f64,
    y: f64,
    width: f64,
    height: f64,
    path: String,
}

/// Reads what [`SCRIPT`] answered for a viewport of `width` by `height`.
pub(crate) fn parse(answer: &str, width: u32, height: u32) -> Result<PageRead, String> {
    let read: RawRead = serde_json::from_str(answer)
        .map_err(|error| format!("the page read is not valid JSON: {error}"))?;
    Ok(PageRead {
        title: read.title,
        width,
        height,
        items: read
            .elements
            .into_iter()
            .map(|item| PageItem {
                role: item.role,
                name: item.name,
                tag: item.tag,
                x: item.x,
                y: item.y,
                width: item.width,
                height: item.height,
                path: item.path,
            })
            .collect(),
    })
}
