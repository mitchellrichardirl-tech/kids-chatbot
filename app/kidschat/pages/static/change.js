// The page for choosing a new PIN or password (ARCHITECTURE.md 7.4, 7.5): the keypad
// for PINs, the ticks beside the rules as the child types, and sending the change to
// the session request (kidschat.pages.session). The rules themselves are in rules.js,
// applied to the lists fetched from the server. Nothing typed is put in the page's
// address, and nothing is kept on the device.
(function () {
  "use strict";

  var form = document.getElementById("change");
  if (!form || !window.kidschatRules) {
    return;
  }
  var keypad = document.getElementById("keypad");
  var save = document.getElementById("save");
  var message = document.getElementById("message");
  var notRight = document.getElementById("not-right");
  var token = document.querySelector('meta[name="csrf"]').content;
  var currentKind = form.dataset.currentKind;
  var longestPin = Number(form.dataset.longestPin);
  var different = form.dataset.different;
  var lists = null;     // from the server; until they arrive nothing can be saved
  var words = {};       // each rule's words, from the server, by the rule's name
  var pins = { current: "", "new": "", again: "" };  // what the keypad has typed
  var active = null;    // the PIN slot the keypad types into
  var sending = false;

  function newKind() {
    return form.querySelector('input[name="kind"]:checked').value;
  }

  // The part of the page for the chosen kind, and the three places something is typed.
  function place(slot) {
    var within = slot === "current" ? form : form.querySelector('.for-kind[data-kind="' + newKind() + '"]');
    return within.querySelector('[data-slot="' + slot + '"]');
  }

  function isPinSlot(slot) {
    return (slot === "current" ? currentKind : newKind()) === "pin";
  }

  function value(slot) {
    return isPinSlot(slot) ? pins[slot] : place(slot).value;
  }

  function say(text, warn) {
    message.textContent = text;
    message.className = warn ? "message warn" : "message";
    notRight.textContent = "";
  }

  // Makes a PIN slot the one the keypad types into, and puts the keypad under it.
  function activate(slot, byHand) {
    active = slot;
    Array.prototype.forEach.call(form.querySelectorAll("button.slot"), function (button) {
      button.classList.toggle("active", button === place(slot));
    });
    keypad.hidden = slot === null;
    if (slot !== null) {
      // Under the slot, and under the line that says whether the two are the same.
      var above = place(slot);
      var next = above.nextElementSibling;
      (next && next.classList.contains("same") ? next : above).after(keypad);
      if (byHand && keypad.scrollIntoView) {
        keypad.scrollIntoView({ block: "nearest" });
      }
    }
  }

  function show() {
    var kind = newKind();
    Array.prototype.forEach.call(form.querySelectorAll(".for-kind"), function (part) {
      part.hidden = part.dataset.kind !== kind;
    });
    ["current", "new", "again"].forEach(function (slot) {
      if (isPinSlot(slot)) {
        place(slot).textContent = new Array(pins[slot].length + 1).join("●");
      }
    });
    var chosen = value("new");
    var failed = lists && chosen !== "" ? window.kidschatRules.check(kind, chosen, lists) : null;
    var now = value("current");
    var isDifferent = chosen.normalize("NFC") !== now.normalize("NFC");
    var part = form.querySelector('.for-kind[data-kind="' + kind + '"]');
    Array.prototype.forEach.call(part.querySelectorAll("li[data-rule]"), function (line) {
      var rule = line.dataset.rule;
      var met = rule === different ? isDifferent : failed !== null && failed.indexOf(rule) === -1;
      var known = chosen !== "" && failed !== null && !(rule === different && now === "");
      line.className = !known ? "" : met ? "met" : "unmet";
    });
    var easy = failed !== null && (failed.indexOf("pin_not_common") !== -1 || failed.indexOf("password_not_common") !== -1);
    var easyLine = part.querySelector(".too-easy");  // its room is kept: nothing jumps
    easyLine.textContent = easy ? easyLine.dataset.words : "";
    var sameLine = part.querySelector(".same");
    var same = chosen !== "" && value("again") === chosen;
    sameLine.textContent = value("again") === "" ? "" : same ? "✓ The two are the same." : "The two are not the same yet.";
    sameLine.className = same ? "same met" : "same";
    save.disabled = sending || !(failed !== null && failed.length === 0 && isDifferent && same && now !== "");
  }

  // The keypad, and a keyboard's digits, type into the active PIN slot.
  function type(digit) {
    if (active !== null && pins[active].length < longestPin) {
      pins[active] += digit;
    }
  }
  function rub() {
    if (active !== null) {
      pins[active] = pins[active].slice(0, -1);
    }
  }
  form.addEventListener("click", function (event) {
    var slot = event.target.closest("button.slot");
    var key = event.target.closest("button[data-digit], button[data-delete]");
    if (slot) {
      activate(slot.dataset.slot, true);
    } else if (key) {
      if (key.hasAttribute("data-delete")) {
        rub();
      } else {
        type(key.getAttribute("data-digit"));
      }
      say("", false);
    } else {
      return;
    }
    show();
  });
  document.addEventListener("keydown", function (event) {
    if (active === null || event.target.closest("input, a")) {
      return;
    }
    if (event.key >= "0" && event.key <= "9") {
      type(event.key);
    } else if (event.key === "Backspace") {
      rub();
    } else {
      return;
    }
    event.preventDefault();
    show();
  });
  form.addEventListener("input", function (event) {
    if (event.target.name === "kind") {
      clearAll(["new", "again"]);
      activate(newKind() === "pin" ? "new" : currentKind === "pin" && pins.current === "" ? "current" : null, true);
    }
    say("", false);
    show();
  });
  form.addEventListener("focusin", function (event) {
    if (event.target.matches("input.field")) {
      activate(null);  // typing in a password field: the keypad is out of the way
    }
  });

  function clearAll(slots) {
    slots.forEach(function (slot) {
      pins[slot] = "";
      Array.prototype.forEach.call(form.querySelectorAll('input[data-slot="' + slot + '"]'), function (field) {
        field.value = "";
      });
    });
  }

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    if (save.disabled || sending) {
      return;
    }
    sending = true;
    say("Saving…", false);
    show();
    var body = new URLSearchParams();
    body.set("current", value("current"));
    body.set("new", value("new"));
    body.set("kind", newKind());
    fetch(form.action, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/x-www-form-urlencoded", "X-CSRF-Token": token, Accept: "application/json" },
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
        if (outcome === "sign_in") {
          window.location.assign("/");
          return;
        }
        if (outcome === "credential") {
          window.location.assign("/again");
          return;
        }
        if (outcome === "forbidden") {
          window.location.reload();
          return;
        }
        sending = false;
        if (outcome === "wrong") {
          clearAll(["current"]);
          if (currentKind === "pin") {
            activate("current");
          } else {
            place("current").focus();
          }
          // Said beside the place it is typed, and brought into view.
          say("", false);
          notRight.textContent = "That's not the one you have now. Try again.";
          notRight.scrollIntoView({ block: "start" });
        } else if (outcome === "rules") {
          // The server names each rule it refused (7.4); the page says them in its words.
          var named = (result.answer.failed || []).map(function (rule) {
            return words[rule] || "It does not meet the rules.";
          });
          clearAll(["new", "again"]);
          if (newKind() === "pin") {
            activate("new");
          }
          say("Not saved. It did not meet: " + named.join(" "), true);
        } else {
          say("Something went wrong, try again.", true);
        }
        show();
      })
      .catch(function () {
        sending = false;
        say("Something went wrong, try again.", true);
        show();
      });
  });

  fetch(form.dataset.lists, { credentials: "same-origin", headers: { Accept: "application/json" } })
    .then(function (response) {
      if (!response.ok) {
        throw new Error("no lists");
      }
      return response.json();
    })
    .then(function (data) {
      data.rules.pin.concat(data.rules.password, [data.different]).forEach(function (rule) {
        words[rule.id] = rule.message;
      });
      lists = window.kidschatRules.prepare(data);
      show();
    })
    .catch(function () {
      say("Something went wrong. Load the page again.", true);
    });

  activate(currentKind === "pin" ? "current" : newKind() === "pin" ? "new" : null);
  show();
})();
