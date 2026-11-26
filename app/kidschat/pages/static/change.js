// Change my PIN or password (ARCHITECTURE.md 7.4; kidschat.pages.family "/change").
// Step 1: the current one. Step 2: the new one, of either kind, with its rules ticked
// as they are met (rules.js; the two lists are the server's own, from /lists) and "Save"
// enabled only when all are. The server checks again on saving and names any rule that
// is not met. Nothing typed is put in the page's address or stored by the browser. After
// a wrong current one the page goes back to step 1 and keeps the new one as typed, so
// that only the current one has to be entered again.
(function () {
  "use strict";

  var form = document.getElementById("change");
  if (!form) {
    return;
  }
  var stepCurrent = document.getElementById("step-current");
  var stepNew = document.getElementById("step-new");
  var message = document.getElementById("message");
  var token = document.querySelector('meta[name="csrf"]').content;
  var currentKind = form.dataset.currentKind;
  var LONGEST_PIN = 8;
  var typed = { current: "", new: "" };  // what the two keypads hold
  var lists = { pins: new Set(), passwords: new Set() };
  var sending = false;
  var refusals = [];  // what the server has refused on this page: { kind, value, rules }

  var WORDS = {
    rejected: "That one can't be used. Look at the rules above.",
    wrong: "That's not the one you have now. Try again.",
    failed: "Something went wrong, try again."
  };

  function say(text, warn) {
    message.textContent = text;
    message.className = warn ? "message warn" : "message";
  }

  function chosenKind() {
    return form.querySelector('input[name="kind"]:checked');
  }

  function newKind() {
    return chosenKind().value;
  }

  function panel(kind) {
    return stepNew.querySelector('.new-one[data-kind="' + kind + '"]');
  }

  function currentValue() {
    var field = document.getElementById("current");
    return field ? field.value : typed.current;
  }

  function newValue() {
    return newKind() === "pin" ? typed.new : document.getElementById("new").value;
  }

  function showDots(entry) {
    var where = form.querySelector('.pin-entry[data-entry="' + entry + '"] .dots');
    if (where) {
      where.textContent = new Array(typed[entry].length + 1).join("●");
    }
  }

  // --- The rules, ticked as they are met --------------------------------------------------

  function unmet() {
    var value = newValue();
    var failed = kidschatRules.check(newKind(), value, lists);
    if (kidschatRules.same(value, currentValue())) {  // whatever the two kinds
      failed.push("different_from_current");
    }
    // The server's word stands over the page's (a list that did not load, say).
    refusals.forEach(function (refused) {
      if (refused.kind === newKind() && refused.value === value) {
        refused.rules.forEach(function (rule) {
          if (failed.indexOf(rule) === -1) {
            failed.push(rule);
          }
        });
      }
    });
    return failed;
  }

  function showRules(failed) {
    var empty = newValue() === "";
    Array.prototype.forEach.call(panel(newKind()).querySelectorAll("[data-rule]"), function (line) {
      var met = failed.indexOf(line.dataset.rule) === -1;
      if (line.classList.contains("warning")) {
        line.hidden = met || empty;  // said only when it is broken (7.4)
      } else {
        line.classList.toggle("met", met && !empty);
      }
    });
    var ready = !empty && failed.length === 0 && !sending;
    Array.prototype.forEach.call(stepNew.querySelectorAll("[data-go]"), function (button) {
      button.disabled = !ready;
    });
  }

  function look() {
    showRules(unmet());
  }

  // --- Typing: the keypads, a keyboard, the fields ----------------------------------------

  function visibleEntry() {
    if (!stepCurrent.hidden) {
      return currentKind === "pin" ? "current" : null;
    }
    return newKind() === "pin" ? "new" : null;
  }

  function press(entry, digit) {
    if (sending) {
      return;
    }
    if (digit === null) {
      typed[entry] = typed[entry].slice(0, -1);
    } else if (typed[entry].length < LONGEST_PIN) {
      typed[entry] += digit;
    }
    showDots(entry);
    say("", false);
    if (entry === "new") {
      look();
    }
  }

  form.addEventListener("click", function (event) {
    var key = event.target.closest("button[data-digit], button[data-delete]");
    if (key) {
      event.preventDefault();
      var entry = key.closest(".pin-entry").dataset.entry;
      press(entry, key.hasAttribute("data-delete") ? null : key.dataset.digit);
      if (event.detail > 0) {
        key.blur();  // pressed with a finger or the mouse: Enter then means "Next" or "Save"
      }
      return;
    }
    if (event.target.closest("button[data-go]")) {
      event.preventDefault();
      go();
      return;
    }
    if (event.detail > 0 && event.target.closest(".kinds label")) {
      // "A password" chosen with a finger or the mouse: typing goes into its field.
      window.setTimeout(function () {
        if (newKind() === "password" && !stepNew.hidden) {
          document.getElementById("new").focus();
        }
      }, 0);
    }
  });

  document.addEventListener("keydown", function (event) {
    var focused = event.target;
    var entry = visibleEntry();
    // A link, a field or a button keeps its own keys. The choice between a PIN and a
    // password is not one of them: with it chosen, the numbers still go to the keypad.
    if (focused.closest("a, input.field") || (focused.closest("button") && !focused.closest(".keypad"))) {
      if (event.key === "Enter" && focused.closest("input.field")) {
        event.preventDefault();
        go();
      }
      return;
    }
    if (!entry) {
      return;
    }
    if (event.key === "Enter" && focused.closest(".keypad button")) {
      return;  // a key reached with Tab: Enter presses that key, as Space does
    }
    if (event.key >= "0" && event.key <= "9") {
      press(entry, event.key);
    } else if (event.key === "Backspace") {
      press(entry, null);
    } else if (event.key === "Enter") {
      go();
    } else {
      return;
    }
    event.preventDefault();
  });

  form.addEventListener("input", function (event) {
    if (!sending) {
      say("", false);
    }
    if (event.target.id === "new") {
      look();
    }
  });

  form.addEventListener("change", function (event) {
    if (event.target.name === "kind") {
      Array.prototype.forEach.call(stepNew.querySelectorAll(".new-one"), function (one) {
        one.hidden = one.dataset.kind !== newKind();
      });
      look();
    }
  });

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    go();
  });

  // --- The two steps ----------------------------------------------------------------------

  function toStep(current) {
    stepCurrent.hidden = !current;
    stepNew.hidden = current;
    if (current) {
      typed.current = "";
      showDots("current");
      var field = document.getElementById("current");
      if (field) {
        field.value = "";
        field.focus();
      }
    } else {
      look();
      // Typing goes on without a click: into the password field, or (from the choice
      // of kind, which a screen reader then reads out with its question) to the keypad.
      (newKind() === "password" ? document.getElementById("new") : chosenKind()).focus();
      stepNew.scrollIntoView();  // on a small screen: the rules and the keypad together
    }
  }

  function go() {
    if (sending) {
      return;
    }
    if (!stepCurrent.hidden) {
      if (currentValue() !== "") {
        say("", false);
        toStep(false);
      }
      return;
    }
    if (newValue() === "" || unmet().length > 0) {
      return;  // "Save" only when every rule is met (7.4)
    }
    save();
  }

  function save() {
    sending = true;
    look();
    say("Checking…", false);
    var sent = { kind: newKind(), value: newValue() };
    var body = new URLSearchParams();
    body.set("current", currentValue());
    body.set("new", sent.value);
    body.set("kind", sent.kind);
    fetch(form.action, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/x-www-form-urlencoded",
        "X-CSRF-Token": token,
        Accept: "application/json"
      },
      body: body
    })
      .then(function (response) {
        return response.json().then(function (answer) {
          return { status: response.status, answer: answer };
        }, function () {
          return { status: response.status, answer: {} };
        });
      })
      .then(function (result) {
        var outcome = result.answer.outcome;
        if (result.status === 200) {
          window.location.assign(form.dataset.next);
          return;
        }
        if (outcome === "locked") {
          var until = result.answer.locked_until ? "?until=" + result.answer.locked_until : "";
          window.location.assign("/too-many-tries" + until);
          return;
        }
        if (result.status === 401 && outcome !== "wrong") {
          // Not signed in any more: to where that is put right.
          window.location.assign(outcome === "credential" ? "/again" : "/");
          return;
        }
        if (outcome === "forbidden") {
          window.location.reload();  // the page's token is out of date (another tab)
          return;
        }
        sending = false;
        if (outcome === "rejected") {
          // The server found a rule unmet that the page had ticked: show which, and
          // do not offer "Save" for this one again.
          sent.rules = result.answer.rules || [];
          refusals.push(sent);
          look();
          say(WORDS.rejected, true);
          return;
        }
        if (outcome === "wrong") {
          toStep(true);
        } else {
          look();
        }
        say(WORDS[outcome] || WORDS.failed, true);
      })
      .catch(function () {
        sending = false;
        look();
        say(WORDS.failed, true);
      });
  }

  // --- The two lists of common PINs and passwords: the server's own files -------------------

  function fetchList(address, into) {
    fetch(address, { credentials: "same-origin" })
      .then(function (response) {
        return response.ok ? response.text() : "";
      })
      .then(function (text) {
        lists[into] = kidschatRules.readList(text);
        look();
      })
      .catch(function () {});  // without a list the page ticks; the server still checks
  }
  fetchList("/lists/common-pins.txt", "pins");
  fetchList("/lists/common-passwords.txt", "passwords");

  toStep(true);
})();
