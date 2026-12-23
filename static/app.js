/* ScopeLock — Lightweight Vanilla JS for smooth UI micro-interactions.
 * Zero frameworks, zero external requests.
 */
(function () {
  "use strict";

  function showToast(message) {
    var container = document.getElementById("toast-container");
    if (!container) {
      container = document.createElement("div");
      container.id = "toast-container";
      container.className = "toast-container";
      document.body.appendChild(container);
    }
    var toast = document.createElement("div");
    toast.className = "toast";
    var dot = document.createElement("span");
    dot.className = "toast-dot";
    var text = document.createElement("span");
    text.textContent = message;
    toast.appendChild(dot);
    toast.appendChild(text);
    container.appendChild(toast);

    setTimeout(function () {
      toast.classList.add("out");
      setTimeout(function () {
        toast.remove();
      }, 220);
    }, 2400);
  }

  // Click delegations
  document.addEventListener("click", function (event) {
    // 1. Mobile sidebar toggle
    if (event.target.closest("[data-toggle-nav]")) {
      document.body.classList.toggle("nav-open");
      return;
    }
    if (event.target.closest("[data-close-nav]")) {
      document.body.classList.remove("nav-open");
      return;
    }

    // 2. Dismissable alerts
    var closeAlert = event.target.closest("[data-dismiss-alert]");
    if (closeAlert) {
      var alertEl = closeAlert.closest(".alert");
      if (alertEl) {
        alertEl.style.transition = "opacity 180ms ease, transform 180ms ease";
        alertEl.style.opacity = "0";
        alertEl.style.transform = "translateY(-4px)";
        setTimeout(function () { alertEl.remove(); }, 180);
      }
      return;
    }

    // 3. Copy to clipboard with toast + button feedback
    var copyBtn = event.target.closest("[data-copy-target]");
    if (copyBtn) {
      var targetId = copyBtn.getAttribute("data-copy-target");
      var input = document.getElementById(targetId);
      if (!input) return;
      var value = input.value || input.textContent || "";
      var originalHTML = copyBtn.innerHTML;
      var toastMsg = copyBtn.getAttribute("data-copy-toast") || "Copied to clipboard";

      function markCopied() {
        copyBtn.textContent = "✓ Copied";
        showToast(toastMsg);
        setTimeout(function () {
          copyBtn.innerHTML = originalHTML;
        }, 1700);
      }

      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(value).then(markCopied).catch(function () {
          if (input.select) input.select();
          document.execCommand("copy");
          markCopied();
        });
      } else {
        if (input.select) input.select();
        document.execCommand("copy");
        markCopied();
      }
      return;
    }

    // 4. Add deliverable / exclusion row
    var addBtn = event.target.closest("[data-add-list-item]");
    if (addBtn) {
      addListRow(
        addBtn.getAttribute("data-add-list-item"),
        addBtn.getAttribute("data-field-name"),
        addBtn.getAttribute("data-placeholder") || "Enter item",
        addBtn.getAttribute("data-bullet-type") || "include"
      );
      return;
    }

    // 5. Remove deliverable / exclusion row
    var remBtn = event.target.closest("[data-remove-list-item]");
    if (remBtn) {
      var rowEl = remBtn.closest(".list-item-row");
      if (rowEl) {
        rowEl.style.transition = "opacity 150ms ease, transform 150ms ease";
        rowEl.style.opacity = "0";
        rowEl.style.transform = "translateX(-8px)";
        setTimeout(function () { rowEl.remove(); }, 150);
      }
      return;
    }

    // 6. Demo credential auto-fill button on login page
    var fillDemo = event.target.closest("[data-fill-demo]");
    if (fillDemo) {
      var emailInput = document.getElementById("email");
      var passInput = document.getElementById("password");
      if (emailInput && passInput) {
        emailInput.value = fillDemo.getAttribute("data-demo-email") || "";
        passInput.value = fillDemo.getAttribute("data-demo-password") || "";
        showToast("Demo credentials filled — click Log in");
      }
      return;
    }

    // 7. Interactive landing mockup lock toggle
    var mockLockBtn = event.target.closest("[data-mock-lock-toggle]");
    if (mockLockBtn) {
      var locked = mockLockBtn.getAttribute("data-locked") === "1";
      var badge = document.getElementById("mock-status-badge");
      var note = document.getElementById("mock-status-note");
      if (!locked) {
        mockLockBtn.setAttribute("data-locked", "1");
        mockLockBtn.textContent = "Reset preview";
        mockLockBtn.className = "btn btn-secondary btn-sm";
        if (badge) {
          badge.className = "badge badge-approved";
          badge.innerHTML = '<span class="badge-dot"></span>Locked';
        }
        if (note) {
          note.textContent = "Locked with timestamp & IP · Ready for invoicing";
        }
        showToast("Scope approved & locked (preview)");
      } else {
        mockLockBtn.setAttribute("data-locked", "0");
        mockLockBtn.textContent = "Simulate approval";
        mockLockBtn.className = "btn btn-accent btn-sm";
        if (badge) {
          badge.className = "badge badge-sent";
          badge.innerHTML = '<span class="badge-dot pulse"></span>Sent';
        }
        if (note) {
          note.textContent = "Waiting for client approval";
        }
      }
      return;
    }

    // 8. Dashboard status filter pills
    var pill = event.target.closest("[data-scope-filter]");
    if (pill) {
      var allPills = document.querySelectorAll("[data-scope-filter]");
      allPills.forEach(function (p) { p.classList.remove("active"); });
      pill.classList.add("active");
      filterScopesTable();
    }
  });

  function addListRow(containerId, fieldName, placeholder, bulletType) {
    var container = document.getElementById(containerId);
    if (!container || !fieldName) return;

    var row = document.createElement("div");
    row.className = "list-item-row";

    var bullet = document.createElement("span");
    bullet.className = "list-bullet " + (bulletType === "exclude" ? "exclude" : "include");
    bullet.setAttribute("aria-hidden", "true");
    bullet.textContent = bulletType === "exclude" ? "✕" : "✓";

    var inputEl = document.createElement("input");
    inputEl.type = "text";
    inputEl.name = fieldName;
    inputEl.placeholder = placeholder;

    var removeBtn = document.createElement("button");
    removeBtn.type = "button";
    removeBtn.className = "list-remove-btn";
    removeBtn.setAttribute("data-remove-list-item", "1");
    removeBtn.setAttribute("aria-label", "Remove item");
    removeBtn.textContent = "×";

    row.appendChild(bullet);
    row.appendChild(inputEl);
    row.appendChild(removeBtn);
    container.appendChild(row);
    inputEl.focus();
  }

  // Keyboard shortcut: Enter inside a deliverable/exclusion input adds a new row
  document.addEventListener("keydown", function (event) {
    if (event.key === "Enter" && event.target.matches(".list-item-row input[type='text']")) {
      event.preventDefault();
      var editor = event.target.closest(".list-editor");
      if (!editor || !editor.id) return;
      var fieldName = event.target.name;
      var bulletType = editor.id.indexOf("exclusion") !== -1 ? "exclude" : "include";
      var placeholder = bulletType === "exclude" ? "Add another exclusion" : "Add another deliverable";
      addListRow(editor.id, fieldName, placeholder, bulletType);
    }
    if (event.key === "Escape") {
      document.body.classList.remove("nav-open");
    }
  });

  // Dashboard instant search + filter
  function filterScopesTable() {
    var activePill = document.querySelector("[data-scope-filter].active");
    var filter = activePill ? activePill.getAttribute("data-scope-filter") : "all";
    var searchInput = document.getElementById("scope-search");
    var query = searchInput ? searchInput.value.trim().toLowerCase() : "";
    var rows = document.querySelectorAll("[data-scope-row]");
    var visibleCount = 0;

    rows.forEach(function (row) {
      var status = row.getAttribute("data-status") || "";
      var pending = row.getAttribute("data-pending") === "1";
      var text = (row.getAttribute("data-search") || "").toLowerCase();

      var statusMatch =
        filter === "all" ||
        (filter === "pending" ? pending : status === filter);
      var queryMatch = !query || text.indexOf(query) !== -1;

      if (statusMatch && queryMatch) {
        row.style.display = "";
        visibleCount += 1;
      } else {
        row.style.display = "none";
      }
    });

    var noMatch = document.getElementById("scopes-no-match");
    if (noMatch) {
      noMatch.style.display = rows.length > 0 && visibleCount === 0 ? "block" : "none";
    }
  }

  document.addEventListener("input", function (event) {
    if (event.target.id === "scope-search") {
      filterScopesTable();
    }

    // Live signature preview on public client approval pages
    if (event.target.matches("[data-sig-input]")) {
      var preview = document.getElementById(event.target.getAttribute("data-sig-input"));
      if (preview) {
        preview.textContent = event.target.value.trim();
      }
    }

    // Live UPI preview on /connect page
    if (event.target.id === "upi_id") {
      var upiOut = document.getElementById("upi-preview-text");
      if (upiOut) {
        var v = event.target.value.trim();
        upiOut.textContent = v ? "upi://pay?pa=" + v + "&am=10000&cu=INR" : "Add a UPI ID to preview payment link";
      }
    }
  });
})();
