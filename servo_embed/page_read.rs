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
    if (tag === 'textarea') return 'textbox';
    if (tag === 'select') return 'combobox';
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

  function nameOf(element, tag) {
    var name = clean(element.getAttribute('aria-label'));
    if (name) return name;
    if (tag === 'img') return clean(element.getAttribute('alt'));
    if (tag === 'input') {
      if (BUTTON_TYPES[inputType(element)]) return clean(element.value);
      return clean(element.getAttribute('placeholder'));
    }
    // Keep the 200-unit limit without cutting a surrogate pair in half.
    var text = clean(element.textContent);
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
    items.push({
      role: role,
      // The host decodes JSON strings into UTF-8, including page-supplied labels.
      name: nameOf(element, tag).toWellFormed(),
      tag: tag,
      x: x,
      y: y,
      width: w,
      height: h,
      path: pathOf()
    });
  }

  function visit(element) {
    branch.push(element);
    var tag = element.tagName.toLowerCase();
    var role = roleOf(element, tag);
    if (role) addItem(element, tag, role);
    for (var child = element.firstElementChild; child && items.length < MAX;
         child = child.nextElementSibling) {
      visit(child);
    }
    if (positions.length === branch.length) {
      // Page getters can reparent a group after we've reused its path.
      if (branch.length > 1 && element.parentElement !== branch[branch.length - 2])
        throw Error('Page changed during read');
      positions.pop();
    }
    if (paths.length === branch.length) paths.pop();
    branch.pop();
  }

  visit(document.body);
  return JSON.stringify({ title: document.title.toWellFormed(), elements: items });
}"#;

/// One control or piece of text that a page draws.
#[derive(Clone, Debug, PartialEq, serde::Serialize)]
pub struct PageItem {
    /// `link`, `button`, `textbox`, `checkbox`, `radio`, `combobox`, `heading`
    /// or `img`, or the element's `role` attribute.
    pub role: String,
    /// What a person can read as the element's name: its `aria-label`, else
    /// the text of an input button or the placeholder of another input, else
    /// the `alt` text of an image, else the element's text.
    pub name: String,
    /// The tag name, in lower case.
    pub tag: String,
    /// In CSS pixels, from the top left of the viewport.
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
    /// The element's place in the page, such as `div:1/a:2`.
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
