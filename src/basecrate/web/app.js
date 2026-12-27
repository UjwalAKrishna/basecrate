"use strict";

// Records are loaded by script tags that call basecrate.table(), because pages opened from
// disk cannot use fetch. Everything from the base is added as text, never as HTML.
const basecrate = (() => {
  const PAGE = 100;
  const NUMBERS = new Set(["number", "percent", "currency", "autoNumber", "count", "rating", "duration"]);
  // Other types could run scripts when opened, so they are offered as downloads.
  const IMAGES = /^image\/(png|jpe?g|gif|webp|avif|bmp)$/;
  const $ = (id) => document.getElementById(id);
  const loaded = new Map();
  const waiting = new Map();
  let schema = null;
  let view = { table: null, rows: [], page: 0, sort: null, down: false };

  function el(tag, props = {}, ...children) {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children);
    return node;
  }

  function plain(value) {
    if (value === null || value === undefined) return "";
    if (Array.isArray(value)) return value.map(plain).filter(Boolean).join(", ");
    if (typeof value !== "object") return String(value);
    return plain(value.filename ?? value.name ?? value.value ?? value.text ?? value.label ?? value.email ?? JSON.stringify(value));
  }

  function duration(total) {
    const sign = total < 0 ? "-" : "";
    const seconds = Math.abs(total);
    const pad = (n) => String(Math.floor(n)).padStart(2, "0");
    const rest = seconds % 60;
    return `${sign}${Math.floor(seconds / 3600)}:${pad((seconds % 3600) / 60)}${rest ? `:${pad(rest)}` : ""}`;
  }

  // The text of a cell, for display, search and sorting.
  function textOf(value, type, options, links) {
    if (value === null || value === undefined) return "";
    if (Array.isArray(value)) return value.map((item) => textOf(item, type, options, links)).join(", ");
    if (options && options.result && ["formula", "rollup", "multipleLookupValues"].includes(type)) {
      return textOf(value, options.result.type, options.result.options, links);
    }
    if (type === "multipleRecordLinks") {
      const id = typeof value === "object" ? value.id : value;
      return links[id] ? links[id][1] || "(no name)" : plain(value);
    }
    if (typeof value === "number") {
      const precision = options && options.precision;
      const fixed = Number.isInteger(precision) ? (n) => n.toFixed(precision) : String;
      if (type === "percent") return `${fixed(Number((value * 100).toPrecision(12)))}%`;
      if (type === "currency") return `${(options && options.symbol) || ""}${fixed(value)}`;
      if (type === "duration") return duration(value);
      return type === "number" ? fixed(value) : String(value);
    }
    if (value === true) return "Yes";
    if (typeof value === "string" && ["dateTime", "createdTime", "lastModifiedTime"].includes(type)) {
      return value.replace(/^(\d{4}-\d\d-\d\d)T(\d\d:\d\d).*Z$/, "$1 $2 UTC");
    }
    return plain(value);
  }

  function filePath(path) {
    return path.split("/").map(encodeURIComponent).join("/");
  }

  function webLink(type, value) {
    if (typeof value !== "string") return null;
    if (type === "email") return `mailto:${value}`;
    return type === "url" && /^https?:\/\//i.test(value) ? value : null;
  }

  function attachment(item, files, full) {
    const path = files[item.id];
    const name = String(item.filename || item.id);
    if (!path) return el("span", { className: "muted" }, `${name} (not downloaded) `);
    const href = filePath(path);
    const isImage = IMAGES.test(item.type || "");
    const props = isImage ? { href, target: "_blank", rel: "noopener" } : { href, download: name };
    if (isImage) {
      const image = el("img", { src: href, alt: name, title: name, loading: "lazy" });
      return full ? el("a", props, image, name) : image;
    }
    return full ? el("a", props, `${name}`) : el("span", { className: "chip" }, name);
  }

  function cell(field, value, data, full) {
    if (value === null || value === undefined) return [];
    const { type, options } = field;
    if (Array.isArray(value)) {
      const separate = (nodes) => (full ? nodes.flatMap((node) => [node, " "]) : nodes);
      if (type === "multipleAttachments") return separate(value.map((item) => attachment(item, data.files, full)));
      if (type === "multipleRecordLinks") {
        return separate(value.map((item) => {
          const id = item && typeof item === "object" ? item.id : item;
          const target = data.links[id];
          const label = textOf(item, type, options, data.links);
          return full && target
            ? el("a", { className: "chip", href: `#${target[0]}/${id}` }, label)
            : el("span", { className: "chip" }, label);
        }));
      }
      if (type === "multipleSelects" || type === "multipleCollaborators") {
        return value.map((item) => el("span", { className: "chip" }, plain(item)));
      }
    }
    const text = textOf(value, type, options, data.links);
    if (type === "singleSelect") return [el("span", { className: "chip" }, text)];
    const href = full && webLink(type, value);
    if (href) return [el("a", { href, target: "_blank", rel: "noopener noreferrer" }, text)];
    return [full ? text : text.slice(0, 200)];
  }

  function load(id) {
    if (loaded.has(id)) return Promise.resolve(loaded.get(id));
    return new Promise((resolve, reject) => {
      waiting.set(id, resolve);
      const script = el("script", { src: `browse/data/${id}.js` });
      script.onerror = () => reject(new Error(`browse/data/${id}.js could not be loaded`));
      document.head.append(script);
    });
  }

  function filter() {
    const { table, data } = view;
    const words = $("search").value.toLowerCase().split(/\s+/).filter(Boolean);
    if (words.length && !data.text) {
      data.text = new Map(data.records.map((record) => [
        record[0],
        [record[0], ...table.fields.map((f) => textOf(record[2][f.id], f.type, f.options, data.links))].join("\n").toLowerCase(),
      ]));
    }
    view.rows = words.length
      ? data.records.filter((record) => words.every((word) => data.text.get(record[0]).includes(word)))
      : [...data.records];
    const field = table.fields.find((f) => f.id === view.sort);
    if (field) {
      const key = (record) => {
        const value = record[2][field.id];
        return typeof value === "number" ? value : textOf(value, field.type, field.options, data.links);
      };
      const compare = (a, b) => {
        if (a === "" || b === "") return (a === "") - (b === "");
        const order = typeof a === "number" && typeof b === "number" ? a - b : String(a).localeCompare(String(b));
        return view.down ? -order : order;
      };
      view.rows = view.rows.map((r) => [key(r), r]).sort((a, b) => compare(a[0], b[0])).map((r) => r[1]);
    }
    view.page = 0;
    draw();
  }

  function draw() {
    const { table, data, rows } = view;
    const pages = Math.max(1, Math.ceil(rows.length / PAGE));
    const head = el("tr", {}, ...table.fields.map((field) => {
      const sorted = view.sort === field.id;
      const button = el("button", { type: "button", title: `${field.type}${field.description ? `: ${field.description}` : ""}` },
        field.name + (sorted ? (view.down ? " \u2193" : " \u2191") : ""));
      button.onclick = () => {
        view.down = sorted && !view.down;
        view.sort = field.id;
        filter();
      };
      const th = el("th", { scope: "col" }, button);
      if (sorted) th.ariaSort = view.down ? "descending" : "ascending";
      return th;
    }));
    const body = rows.slice(view.page * PAGE, (view.page + 1) * PAGE).map((record) => {
      const cells = table.fields.map((field) => {
        const content = cell(field, record[2][field.id], data, false);
        const td = el("td", { className: NUMBERS.has(field.type) ? "number" : "" });
        if (field.id === table.primary) {
          const name = textOf(record[2][field.id], field.type, field.options, data.links);
          const open = el("button", { type: "button", className: "open" }, name.slice(0, 200) || "(no name)");
          open.onclick = () => { location.hash = `${table.id}/${record[0]}`; };
          td.append(open);
        } else {
          td.append(...content);
        }
        return td;
      });
      return el("tr", {}, ...cells);
    });
    $("grid").replaceChildren(el("table", {}, el("thead", {}, head), el("tbody", {}, ...body)));
    $("grid").scrollTop = 0;
    $("count").textContent = rows.length === data.records.length
      ? `${rows.length} records`
      : `${rows.length} of ${data.records.length} records`;
    $("page").textContent = `Page ${view.page + 1} of ${pages}`;
    $("back").disabled = view.page === 0;
    $("next").disabled = view.page + 1 >= pages;
  }

  function showRecord(id) {
    const { table, data } = view;
    const record = data.records.find((item) => item[0] === id);
    if (!record) return;
    const primary = table.fields.find((field) => field.id === table.primary);
    $("record-title").textContent = (primary && textOf(record[2][primary.id], primary.type, primary.options, data.links)) || "(no name)";
    $("record-meta").textContent = `${table.name}, ${id}, created ${textOf(record[1], "createdTime")}`;
    $("cells").replaceChildren(...table.fields.flatMap((field) => {
      const content = cell(field, record[2][field.id], data, true);
      return content.length ? [el("dt", {}, field.name), el("dd", {}, ...content)] : [];
    }));
    if (!$("record").open) $("record").showModal();
    $("record").scrollTop = 0;
  }

  async function route() {
    const [tableId, recordId] = location.hash.slice(1).split("/");
    const table = schema.tables.find((item) => item.id === tableId) || schema.tables[0];
    if (!table) {
      $("grid").textContent = "This base has no tables.";
      return;
    }
    if (view.table !== table) {
      let data;
      try {
        data = await load(table.id);
      } catch (error) {
        $("grid").textContent = error.message;
        return;
      }
      if (location.hash.slice(1).split("/")[0] !== (tableId || "")) return; // moved on while loading
      view = { table, data, rows: [], page: 0, sort: null, down: false };
      $("search").value = "";
      $("table").textContent = table.name;
      for (const link of $("tables").children) {
        if (link.hash === `#${table.id}`) link.setAttribute("aria-current", "page");
        else link.removeAttribute("aria-current");
      }
      filter();
    }
    if (recordId) showRecord(recordId);
    else if ($("record").open) $("record").close();
  }

  $("search").oninput = filter;
  $("back").onclick = () => { view.page -= 1; draw(); };
  $("next").onclick = () => { view.page += 1; draw(); };
  $("close").onclick = () => $("record").close();
  $("record").onclose = () => { if (location.hash.includes("/")) location.hash = view.table.id; };

  return {
    schema(value) {
      schema = value;
      document.title = `${value.base.name} (archive)`;
      $("base").textContent = value.base.name;
      $("pulled").textContent = `${value.base.id}, archived ${textOf(value.pulledAt, "createdTime")}`;
      $("tables").replaceChildren(...value.tables.map((table) =>
        el("a", { href: `#${table.id}`, title: table.description || "" },
          el("span", {}, table.name), el("span", { className: "muted" }, String(table.records)))));
      addEventListener("hashchange", route);
      route();
    },
    table(value) {
      loaded.set(value.id, value);
      const resolve = waiting.get(value.id);
      if (resolve) resolve(value);
    },
  };
})();
