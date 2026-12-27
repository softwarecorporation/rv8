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

  function inputType(element) {
    var type = element.getAttribute('type');
    return type ? String(type).toLowerCase() : 'text';
  }

  function roleOf(element, tag) {
    var role = element.getAttribute('role');
    if (role) return String(role).trim().toLowerCase().toWellFormed();
    if (tag === 'a') return element.hasAttribute('href') ? 'link' : '';
    if (tag === 'button') return 'button';
    if (tag === 'summary' && element.matches('details > summary:first-of-type')) return 'button';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'select') return element.multiple || element.size > 1 ? 'listbox' : 'combobox';
    if (tag === 'img') return 'img';
    if (/^h[1-6]$/.test(tag)) return 'heading';
    if (tag === 'input') {
      var type = inputType(element);
      if (BUTTON_TYPES[type]) return 'button';
      if (type === 'checkbox') return 'checkbox';
      if (type === 'radio') return 'radio';
      if (TEXT_TYPES[type]) return 'textbox';
    }
    return '';
  }

  // A noneditable island can still hold part of the editor's value.
  function editor(node) {
    return /^(?:true|plaintext-only)?$/i.test(node.getAttribute('contenteditable'));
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

  function nameOf(element, tag) {
    var name = clean(element.getAttribute('aria-label'));
    if (name) return name;
    if (tag === 'img') return clean(element.getAttribute('alt'));
    if (tag === 'input') {
      if (BUTTON_TYPES[inputType(element)]) return clean(element.value);
      return clean(element.getAttribute('placeholder'));
    }
    // textContent on a textarea is its initial value, not a label.
    if (tag === 'textarea') return clean(element.getAttribute('placeholder'));
    return null;
  }

  function textName(element, tag) {
    // Skip normalizing the tail only if the prefix also settles whether
    // the 200th UTF-16 unit starts a surrogate pair.
    var raw = element.textContent;
    var text = raw && raw.length > 256 ? clean(raw.slice(0, 256)) : '';
    if (text.length <= 200) text = clean(raw);
    if (!text && tag === 'button') {
      var image = element.firstElementChild;
      if (image && image.tagName === 'IMG' && !image.nextElementSibling &&
          clean(image.getAttribute('aria-hidden')).toLowerCase() !== 'true' &&
          Element.prototype.checkVisibility.call(image, {visibilityProperty: true})) {
        text = nameOf(image, 'img');
      }
    }
    return text.slice(0, text.codePointAt(199) > 0xffff ? 199 : 200);
  }

  var items = [];
  var branch = [];
  var paths = [''];
  var positions = [];

  // paths covers the prefix of the active branch already needed by visible
  // items. Each missing level advances to a new child, counting hidden siblings.
  function pathOf() {
    for (var i = paths.length; i < branch.length; ++i) {
      var parent = branch[i - 1];
      var node = branch[i];
      if (node.nodeType === 11) {
        paths.push((i === 1 ? '' : paths[i - 1] + '/') + '#shadow-root');
        continue;
      }
      var cursor = positions[i - 1];
      if (!cursor) {
        cursor = { last: null, counts: Object.create(null) };
        positions[i - 1] = cursor;
      }
      do {
        cursor.last = cursor.last ? cursor.last.nextElementSibling : parent.firstElementChild;
        if (!cursor.last) throw Error('Page changed during read');
        var name = cursor.last.tagName;
        cursor.counts[name] = (cursor.counts[name] || 0) + 1;
      } while (cursor.last !== node);
      var prefix = i === 1 ? '' : paths[i - 1] + '/';
      paths.push(prefix + name.toLowerCase() + ':' + cursor.counts[name]);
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

  function addItem(element, tag, role) {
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
    for (var i = clips.length; i < branch.length - 1; ++i)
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
    items.push({
      role: role,
      // The host decodes JSON strings into UTF-8, including page-supplied labels.
      name: nameOf(element, tag)?.toWellFormed(),
      tag: tag,
      x: x,
      y: y,
      width: w,
      height: h,
      path: pathOf()
    });
    return items[items.length - 1];
  }

  function visit(element, shadow, naming) {
    branch.push(element);
    var sensitive = false;
    if (!shadow) {
      var tag = element.tagName.toLowerCase();
      sensitive = naming && (tag === 'textarea' || editor(element));
      var role = roleOf(element, tag);
      var item = role && addItem(element, tag, role);
      if (item && item.name === undefined) naming = true;
    }
    for (var child = element.firstElementChild; child && items.length < MAX;
         child = child.nextElementSibling) {
      if (visit(child, false, naming && !sensitive)) sensitive = true;
    }
    // textContent excludes the shadow tree, but a slot can place light DOM
    // text (including a bare Text node) inside an editor in that tree.
    var root = !shadow && element.shadowRoot;
    if (root && root.nodeType === 11) {
      if (naming && !sensitive) {
        for (var node = element.firstChild; node; node = node.nextSibling) {
          var slot = node.assignedSlot;
          if (slot && insideEditor(slot)) {
            sensitive = true;
            break;
          }
        }
      }
      if (items.length < MAX) visit(root, true, false);
    }
    // Only use fallback text once the walk rules out embedded editors.
    if (child) sensitive = true;
    if (item && item.name === undefined)
      item.name = sensitive || insideEditor(element) ? '' : textName(element, tag).toWellFormed();
    if (positions.length === branch.length) {
      // Page getters can reparent a group after we've reused its path.
      if (!shadow && branch.length > 1 && element.parentNode !== branch[branch.length - 2])
        throw Error('Page changed during read');
      positions.pop();
    }
    if (paths.length === branch.length) paths.pop();
    if (clips.length === branch.length) clips.pop();
    branch.pop();
    return sensitive;
  }

  visit(document.body);
  return JSON.stringify({ title: document.title.toWellFormed(), elements: items });
}"#;

/// One control or piece of text that a page draws.
#[derive(Clone, Debug, PartialEq, serde::Serialize)]
pub struct PageItem {
    /// `link`, `button`, `textbox`, `checkbox`, `radio`, `combobox`, `listbox`,
    /// `heading` or `img`, or the element's `role` attribute.
    pub role: String,
    /// What a person can read as the element's name: its `aria-label`, else
    /// the text of an input button or the placeholder of another input, else
    /// a textarea's placeholder, the `alt` text of an image, else text outside editors.
    /// An unnamed button with a single visible image uses the image's name.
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
