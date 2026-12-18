document.addEventListener("DOMContentLoaded", function () {
  if (typeof DataTable === "undefined") {
    return;
  }

  const nonFilterableTitles = new Set([
    "",
    "Aktion",
    "Aktionen",
    "Bedienung"
  ]);

  const houseNumberPattern = /(?:^|[\s,])(\d{1,4}(?:\s*[a-z])?(?:\s*[-–/]\s*\d{1,4}(?:\s*[a-z])?)?)(?=[\s,]|$)/gi;

  function addressParts(value) {
    const match = Array.from(value.matchAll(houseNumberPattern)).at(-1);
    if (!match) return null;

    return {
      number: match[1].toLowerCase()
        .replace(/\s+/g, "")
        .replace("–", "-")
        .replace(/\b0+(?=\d)/g, ""),
      text: value.slice(0, match.index) + " " + value.slice(match.index + match[0].length)
    };
  }

  function normalizeAddress(value) {
    return value.toLowerCase().normalize("NFD").replace(/\p{M}/gu, "");
  }

  function addressSearch(value) {
    const query = addressParts(value.trim().replace(/^["„“](.+)["“”]$/, "$1"));
    if (!query || !/\p{L}/u.test(query.text)) return value;

    const terms = normalizeAddress(query.text).split(/[\s,]+/).filter(Boolean);
    return cell => {
      const text = normalizeAddress(cell);
      return terms.every(term => text.includes(term))
        && addressParts(cell.split(",", 1)[0])?.number === query.number;
    };
  }

  document.querySelectorAll(
    "table.datatable"
  ).forEach(function (table) {
    const tableHead = table.tHead;

    if (
      !tableHead
      || tableHead.rows.length === 0
    ) {
      return;
    }

    const titleRow = tableHead.rows[0];
    const titleCells = Array.from(
      titleRow.cells
    );

    const filterRow = document.createElement(
      "tr"
    );

    filterRow.className =
      "datatable-filter-row";

    filterRow.setAttribute(
      "data-dt-order",
      "disable"
    );

    const filterInputs = [];
    const disabledColumnIndexes = [];

    titleCells.forEach(
      function (titleCell, columnIndex) {
        const filterCell =
          document.createElement("th");

        const title =
          titleCell.textContent.trim();

        const filterDisabled = (
          titleCell.dataset.filter === "false"
          || nonFilterableTitles.has(title)
        );

        if (filterDisabled) {
          disabledColumnIndexes.push(
            columnIndex
          );
        } else {
          const input =
            document.createElement("input");

          input.type = "search";
          input.placeholder = title;
          input.setAttribute(
            "aria-label",
            `${title} filtern`
          );

          input.addEventListener(
            "click",
            function (event) {
              event.stopPropagation();
            }
          );

          input.addEventListener(
            "keydown",
            function (event) {
              if (event.key === "Enter" && input.form) event.preventDefault();
              event.stopPropagation();
            }
          );

          filterCell.appendChild(
            input
          );

          filterInputs.push({
            columnIndex: columnIndex,
            isAddress: titleCell.dataset.filter === "address",
            input: input
          });
        }

        filterRow.appendChild(
          filterCell
        );
      }
    );

    tableHead.appendChild(
      filterRow
    );

    const stateOptions = {};
    if (table.dataset.preferencesUrl) {
      let saveTimer = null;
      let pendingState = null;
      let resetting = false;
      const notice = document.createElement("div");
      notice.className = "alert alert-warning";
      notice.hidden = true;
      notice.setAttribute("role", "status");
      notice.textContent = "Die Tabellenfilter konnten nicht gespeichert werden. Bitte die Seite neu laden.";
      table.before(notice);
      function saveState() {
        clearTimeout(saveTimer);
        if (!pendingState || resetting) return;
        const state = pendingState;
        pendingState = null;
        fetch(table.dataset.preferencesUrl, {
          method: "POST", credentials: "same-origin", keepalive: true,
          headers: {"Content-Type": "application/json", "X-CSRFToken": table.dataset.csrf},
          body: JSON.stringify({state, version: table.dataset.preferencesVersion || ""})
        }).then(response => { notice.hidden = response.ok; }).catch(() => { notice.hidden = false; });
      }
      stateOptions.stateSave = true;
      stateOptions.stateDuration = 0;
      stateOptions.stateLoadCallback = () => {
        try { return JSON.parse(table.dataset.savedState || "null"); } catch { return null; }
      };
      stateOptions.stateSaveCallback = (settings, data) => {
        pendingState = data;
        clearTimeout(saveTimer);
        saveTimer = setTimeout(saveState, 300);
      };
      window.addEventListener("pagehide", saveState);
      document.querySelectorAll("[data-reset-preferences]").forEach(link => {
        if (link.dataset.resetPreferences === table.dataset.preferencesView) {
          link.addEventListener("click", () => { resetting = true; clearTimeout(saveTimer); });
        }
      });
    } else if (table.dataset.stateKey) {
      const prefix = `datatable:${table.dataset.stateKey}:${window.location.pathname}:`;
      const storageKey = prefix + window.location.search;
      stateOptions.stateSave = true;
      stateOptions.stateDuration = -1;
      stateOptions.stateSaveCallback = (settings, data) => {
        try {
          window.sessionStorage.setItem(storageKey, JSON.stringify(data));
        } catch {}
      };
      stateOptions.stateLoadCallback = () => {
        try {
          return JSON.parse(window.sessionStorage.getItem(storageKey) || "null");
        } catch {
          return null;
        }
      };
      document.querySelectorAll("[data-reset-table-state]").forEach(link => {
        if (link.dataset.resetTableState !== table.dataset.stateKey) return;
        link.addEventListener("click", () => {
          try {
            const storage = window.sessionStorage;
            for (let index = storage.length - 1; index >= 0; index -= 1) {
              const key = storage.key(index);
              if (key?.startsWith(prefix)) storage.removeItem(key);
            }
          } catch {}
        });
      });
    }

    const addressFilter = filterInputs.find(filter => filter.isAddress);
    if (addressFilter && stateOptions.stateSave) {
      const {columnIndex, input} = addressFilter;
      stateOptions.stateLoadParams = (settings, data) => {
        const search = data.columns?.[columnIndex]?.search;
        if (typeof search?.search === "string") {
          input.value = search.search;
          search.search = addressSearch(input.value);
        }
      };
      stateOptions.stateSaveParams = (settings, data) => {
        data.columns[columnIndex].search.search = input.value;
      };
    }

    const dataTable = new DataTable(
      table,
      {
        titleRow: 0,
        ...stateOptions,
        ordering: true,
        searching: true,
        paging: true,
        info: true,
        autoWidth: false,
        pageLength: 25,
        lengthMenu: [
          [10, 25, 50, 100, -1],
          [10, 25, 50, 100, "Alle"]
        ],
        order: [],
        layout: {
          topStart: "pageLength",
          topEnd: "search",
          bottomStart: "info",
          bottomEnd: "paging"
        },
        language: {
          search: "Suche:",
          searchPlaceholder: "Tabelle durchsuchen",
          lengthMenu: "_MENU_ Einträge pro Seite",
          info: "_START_ bis _END_ von _TOTAL_ Einträgen",
          infoEmpty: table.dataset.infoEmpty || "Keine Einträge vorhanden",
          infoFiltered: "(gefiltert aus _MAX_ Einträgen)",
          zeroRecords: "Keine passenden Einträge gefunden",
          emptyTable: table.dataset.emptyMessage || "Keine Daten vorhanden",
          paginate: {
            first: "Erste",
            previous: "Zurück",
            next: "Weiter",
            last: "Letzte"
          }
        },
        columnDefs: disabledColumnIndexes.length
          ? [
              {
                targets: disabledColumnIndexes,
                orderable: false,
                searchable: false
              }
            ]
          : []
      }
    );

    filterInputs.forEach(
      function (filter) {
        const column = dataTable.column(
          filter.columnIndex
        );
        if (!filter.isAddress) filter.input.value = column.search();

        filter.input.addEventListener(
          "input",
          function () {
            const searchValue =
              filter.input.value;

            if (
              column.search()
              !== searchValue
            ) {
              column
                .search(filter.isAddress ? addressSearch(searchValue) : searchValue)
                .draw();
            }
          }
        );
      }
    );
  });
});
