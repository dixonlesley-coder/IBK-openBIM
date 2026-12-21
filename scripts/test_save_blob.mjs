import assert from "node:assert/strict";
import { pickerTypesFor, saveBlob, saveFromFetch } from "../frontend/src/lib/saveBlob.js";

function makeAnchorMock() {
  const clicks = [];
  const revoked = [];
  const doc = {
    body: {
      appendChild(el) { el._attached = true; },
    },
    createElement(tag) {
      return {
        tag,
        href: "",
        download: "",
        click() { clicks.push({ href: this.href, download: this.download }); },
        remove() { this._attached = false; },
      };
    },
  };
  const urlApi = {
    createObjectURL(blob) { return `blob:mock/${blob.size}`; },
    revokeObjectURL(u) { revoked.push(u); },
  };
  return { doc, urlApi, clicks, revoked };
}

// 1. pickerTypesFor maps known extensions and returns [] for unknown
{
  const xlsx = pickerTypesFor("Erlass BOQ (with Audit).xlsx");
  assert.equal(xlsx.length, 1);
  assert.equal(xlsx[0].description, "Excel Workbook");
  assert.deepEqual(
    xlsx[0].accept["application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"],
    [".xlsx"],
  );
  assert.deepEqual(pickerTypesFor("report.unknownext"), []);
}

// 2. saveBlob uses showSaveFilePicker when available and writes the blob cleanly
{
  let pickerOpts = null;
  let written = null;
  let closed = false;
  const { doc, urlApi, clicks } = makeAnchorMock();
  const win = {
    document: doc,
    URL: urlApi,
    async showSaveFilePicker(opts) {
      pickerOpts = opts;
      return {
        name: "Custom Folder BOQ.xlsx",
        async createWritable() {
          return {
            async write(b) { written = b; },
            async close() { closed = true; },
          };
        },
      };
    },
  };
  const blob = new Blob(["xlsx-bytes"], { type: "application/octet-stream" });
  const out = await saveBlob(blob, "Erlass BOQ (with Audit).xlsx", { win });
  assert.deepEqual(out, { name: "Custom Folder BOQ.xlsx", saved: true, cancelled: false });
  assert.equal(pickerOpts.id, "ibk-openbim-export");
  assert.equal(pickerOpts.suggestedName, "Erlass BOQ (with Audit).xlsx");
  assert.equal(pickerOpts.types.length, 1);
  assert.equal(written, blob);
  assert.equal(closed, true);
  assert.equal(clicks.length, 0);
}

// 3. saveBlob AbortError returns cancelled without triggering anchor fallback
{
  const { doc, urlApi, clicks } = makeAnchorMock();
  const win = {
    document: doc,
    URL: urlApi,
    async showSaveFilePicker() {
      const err = new Error("User cancelled");
      err.name = "AbortError";
      throw err;
    },
  };
  const blob = new Blob(["xlsx-bytes"]);
  const out = await saveBlob(blob, "Erlass BOQ.xlsx", { win });
  assert.deepEqual(out, { name: "", saved: false, cancelled: true });
  assert.equal(clicks.length, 0);
}

// 4. saveFromFetch opens picker BEFORE invoking fetchBlobFn and writes result
{
  const order = [];
  let written = null;
  let closed = false;
  const { doc, urlApi, clicks } = makeAnchorMock();
  const win = {
    document: doc,
    URL: urlApi,
    async showSaveFilePicker(opts) {
      order.push(`picker:${opts.suggestedName}`);
      return {
        name: "Picked BOQ.xlsx",
        async createWritable() {
          order.push("createWritable");
          return {
            async write(b) { written = b; order.push("write"); },
            async close() { closed = true; order.push("close"); },
          };
        },
      };
    },
  };
  const blob = new Blob(["boq-bytes"]);
  const out = await saveFromFetch("Erlass BOQ (with Audit).xlsx", async () => {
    order.push("fetch");
    return { blob, name: "Server BOQ.xlsx", meta: { document: "client" } };
  }, { win });
  assert.deepEqual(order, ["picker:Erlass BOQ (with Audit).xlsx", "fetch", "createWritable", "write", "close"]);
  assert.deepEqual(out, { name: "Picked BOQ.xlsx", saved: true, cancelled: false, meta: { document: "client" } });
  assert.equal(written, blob);
  assert.equal(closed, true);
  assert.equal(clicks.length, 0);
}

// 5. saveFromFetch cancels immediately on AbortError WITHOUT calling fetchBlobFn
{
  let fetchCalled = false;
  const { doc, urlApi, clicks } = makeAnchorMock();
  const win = {
    document: doc,
    URL: urlApi,
    async showSaveFilePicker() {
      const err = new Error("Cancelled");
      err.name = "AbortError";
      throw err;
    },
  };
  const out = await saveFromFetch("BOQ.xlsx", async () => {
    fetchCalled = true;
    return { blob: new Blob(["x"]), name: "BOQ.xlsx" };
  }, { win });
  assert.deepEqual(out, { name: "", saved: false, cancelled: true, meta: null });
  assert.equal(fetchCalled, false);
  assert.equal(clicks.length, 0);
}

// 6. saveFromFetch does NOT call createWritable when fetchBlobFn throws
{
  let writableOpened = false;
  const { doc, urlApi } = makeAnchorMock();
  const win = {
    document: doc,
    URL: urlApi,
    async showSaveFilePicker() {
      return {
        name: "Picked.xlsx",
        async createWritable() { writableOpened = true; },
      };
    },
  };
  await assert.rejects(
    () => saveFromFetch("BOQ.xlsx", async () => { throw new Error("500 server error"); }, { win }),
    /500 server error/,
  );
  assert.equal(writableOpened, false);
}

// 7. saveFromFetch falls back to <a download> when showSaveFilePicker is unavailable or throws NotAllowedError
{
  const { doc, urlApi, clicks } = makeAnchorMock();
  const win = {
    document: doc,
    URL: urlApi,
    async showSaveFilePicker() {
      const err = new Error("Not allowed");
      err.name = "NotAllowedError";
      throw err;
    },
  };
  const blob = new Blob(["csv,data"], { type: "text/csv" });
  const out = await saveFromFetch("Estimate.csv", async () => ({
    blob,
    name: "Estimate: L1/L2.csv",
    meta: { document: "" },
  }), { win });
  assert.deepEqual(out, { name: "Estimate - L1 - L2.csv", saved: true, cancelled: false, meta: { document: "" } });
  assert.equal(clicks.length, 1);
  assert.equal(clicks[0].download, "Estimate - L1 - L2.csv");
}

console.log("test_save_blob: all 7 assertions passed");
process.exit(0);
