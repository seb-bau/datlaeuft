(function () {
  function tableValues(table, dataTable) {
    const header = table.tHead.rows[0];
    const rows = dataTable
      ? dataTable.rows({search: "applied", order: "applied", page: "all"}).nodes()
      : table.tBodies[0].rows;
    const values = row => Array.from(row.cells)
      .filter((cell, index) => header.cells[index].dataset?.export !== "false")
      .map(cell => cell.textContent.replace(/\s+/g, " ").trim());
    return [values(header), ...Array.from(rows, values)];
  }

  function csvFile(rows) {
    function quote(value) {
      const text = /^[=+\-@]/.test(value) ? "'" + value : value;
      return '"' + text.replaceAll('"', '""') + '"';
    }

    const lines = rows.map(row => row.map(quote).join(";"));
    return new Blob(["\uFEFF", lines.join("\r\n"), "\r\n"], {type: "text/csv;charset=utf-8"});
  }

  async function excelFile(rows, title) {
    if (!window.ExcelJS) {
      await new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = "https://cdn.jsdelivr.net/npm/exceljs@4.4.0/dist/exceljs.min.js";
        script.integrity = "sha384-Pqp51FUN2/qzfxZxBCtF0stpc9ONI6MYZpVqmo8m20SoaQCzf+arZvACkLkirlPz";
        script.crossOrigin = "anonymous";
        script.onload = resolve;
        script.onerror = reject;
        document.head.append(script);
      });
    }

    const workbook = new window.ExcelJS.Workbook();
    const sheet = workbook.addWorksheet(title, {views: [{state: "frozen", ySplit: 1}]});
    sheet.addRows(rows);
    const header = sheet.getRow(1);
    header.font = {bold: true, color: {argb: "FFFFFFFF"}};
    header.fill = {type: "pattern", pattern: "solid", fgColor: {argb: "FF066B53"}};
    header.height = 21;
    sheet.autoFilter = {from: "A1", to: {row: rows.length, column: rows[0].length}};
    sheet.columns.forEach((column, index) => {
      const length = rows.reduce((max, row) => Math.max(max, row[index].length), 10);
      column.width = Math.min(length + 4, 60);
      if (length > 56) column.alignment = {wrapText: true};
    });
    return new Blob([await workbook.xlsx.writeBuffer()], {
      type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    });
  }

  function download(file, filename) {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(file);
    link.download = filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }

  function bindExport(menu) {
    const table = document.getElementById(menu.dataset.exportTable);
    const dataTable = window.DataTable?.isDataTable(table) ? new DataTable(table) : null;
    const body = table.tBodies[0];
    const toggle = menu.querySelector(".dropdown-toggle");
    const label = toggle.querySelector("span");
    const error = menu.querySelector('[role="alert"]');
    let busy = false;

    function updateButton() {
      const hasRows = body.rows[0]?.cells.length === table.tHead.rows[0].cells.length;
      toggle.disabled = busy || !hasRows;
      label.textContent = busy ? "Export läuft …" : "Exportieren";
    }

    new MutationObserver(updateButton).observe(body, {childList: true});
    updateButton();

    menu.querySelectorAll("[data-format]").forEach(button => {
      button.addEventListener("click", async () => {
        if (toggle.disabled) return;
        bootstrap.Dropdown.getInstance(toggle)?.hide();
        busy = true;
        updateButton();
        error.hidden = true;
        const format = button.dataset.format;
        try {
          const rows = tableValues(table, dataTable);
          const file = format === "csv" ? csvFile(rows) : await excelFile(rows, menu.dataset.sheet);
          download(file, menu.dataset.filename + "." + format);
        } catch {
          error.textContent = "Der Export ist fehlgeschlagen. Bitte erneut versuchen.";
          error.hidden = false;
        } finally {
          busy = false;
          updateButton();
        }
      });
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("[data-export-table]").forEach(bindExport);
  });
})();
