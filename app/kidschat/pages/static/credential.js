// The parent's forms where a PIN or password is chosen (ARCHITECTURE.md 7.4;
// kidschat.pages.manage): add an account, reset its PIN or password, change the parent
// password. The rules are stated in the page before anything is typed; this script ticks
// each one as it is met, says at once when a PIN or password is too easy to guess, and
// enables the button to save only when every rule is met. The rules themselves are in
// rules.js, applied to the lists fetched from the server (/rules.json). The forms are
// ordinary forms: they are sent as they are, and the server checks everything again and
// names any rule not met. If the lists cannot be fetched, the button stays usable.
(function () {
  "use strict";

  if (!window.kidschatRules) {
    return;
  }

  function setUp(form) {
    var field = form.querySelector("[data-check]");
    var again = form.querySelector("[data-again]");
    var current = form.querySelector("[data-current]");
    var save = form.querySelector("[data-save]");
    var different = form.dataset.different || null;
    var lists = null;

    function kind() {
      if (form.dataset.kind) {
        return form.dataset.kind;
      }
      var chosen = form.querySelector('input[name="kind"]:checked');
      return chosen ? chosen.value : "pin";
    }

    function show() {
      var k = kind();
      Array.prototype.forEach.call(form.querySelectorAll(".for-kind"), function (part) {
        part.hidden = part.dataset.kind !== k;
      });
      field.inputMode = k === "pin" ? "numeric" : "text";
      if (lists === null) {
        return;
      }
      var chosen = field.value;
      var failed = chosen === "" ? null : window.kidschatRules.check(k, chosen, lists);
      var now = current ? current.value : "";
      var isDifferent = chosen.normalize("NFC") !== now.normalize("NFC");
      var part = form.querySelector('.for-kind[data-kind="' + k + '"]');
      Array.prototype.forEach.call(part.querySelectorAll("li[data-rule]"), function (line) {
        var rule = line.dataset.rule;
        var met = rule === different ? isDifferent : failed !== null && failed.indexOf(rule) === -1;
        var known = failed !== null && !(rule === different && now === "");
        line.className = !known ? "" : met ? "met" : "unmet";
      });
      var easyLine = part.querySelector(".too-easy");
      if (easyLine) {
        var easy = failed !== null && (failed.indexOf("pin_not_common") !== -1 || failed.indexOf("password_not_common") !== -1);
        easyLine.textContent = easy ? easyLine.dataset.words : "";
      }
      var same = true;
      if (again) {
        var sameLine = form.querySelector(".same");
        same = chosen !== "" && again.value === chosen;
        sameLine.textContent = again.value === "" ? "" : same ? "✓ The two are the same." : "The two are not the same yet.";
        sameLine.className = same ? "same met" : "same";
      }
      var ready = failed !== null && failed.length === 0 && same;
      if (current) {
        ready = ready && now !== "" && isDifferent;
      }
      save.disabled = !ready;
    }

    form.addEventListener("input", function (event) {
      if (event.target.name === "kind") {
        field.value = "";
      }
      show();
    });

    save.disabled = true;  // until the lists are here and every rule is met
    show();
    fetch(form.dataset.lists, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("no lists");
        }
        return response.json();
      })
      .then(function (data) {
        lists = window.kidschatRules.prepare(data);
        show();
      })
      .catch(function () {
        save.disabled = false;  // the server checks the rules and names any not met
      });
  }

  Array.prototype.forEach.call(document.querySelectorAll("form.credential-form"), setUp);
})();
