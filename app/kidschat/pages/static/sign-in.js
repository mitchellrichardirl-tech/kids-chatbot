// The sign-in form: the on-page keypad for a PIN (ARCHITECTURE.md 7.5), and sending
// the PIN or password to the session request, whose answer is a short JSON body
// (kidschat.pages.session). Nothing typed is put in the page's address or its history.
(function () {
  "use strict";

  var form = document.getElementById("sign-in");
  if (!form) {
    return;
  }
  var dots = document.getElementById("dots");
  var field = document.getElementById("credential");
  var message = document.getElementById("message");
  var go = document.getElementById("go");
  var tokenTag = document.querySelector('meta[name="csrf"]');
  var LONGEST_PIN = 8;
  var pin = "";
  var sending = false;

  var WORDS = {
    wrong: "That's not right. Try again.",
    busy: "Please wait a moment, then try again.",
    refused: "That one can't sign in right now. Ask a parent.",
    failed: "Something went wrong, try again."
  };
  var CHECKING = "Checking…";

  function showPin() {
    if (dots) {
      dots.textContent = new Array(pin.length + 1).join("●");
    }
  }

  function say(text, warn) {
    message.textContent = text;
    message.className = warn ? "message warn" : "message";
  }

  function credential() {
    return field ? field.value : pin;
  }

  function clearCredential() {
    pin = "";
    showPin();
    if (field) {
      field.value = "";
      field.focus();
    }
  }

  function busy(isBusy) {
    sending = isBusy;
    go.disabled = isBusy;
  }

  form.addEventListener("click", function (event) {
    var key = event.target.closest("button[data-digit], button[data-delete]");
    if (!key) {
      return;
    }
    event.preventDefault();
    say("", false);
    if (key.hasAttribute("data-delete")) {
      pin = pin.slice(0, -1);
    } else if (pin.length < LONGEST_PIN) {
      pin += key.getAttribute("data-digit");
    }
    showPin();
  });

  // A keyboard works too: digits, Backspace and Enter (also while a tapped key still has
  // the focus; not while a link or another button has it).
  if (dots) {
    document.addEventListener("keydown", function (event) {
      var focused = event.target;
      if (focused.closest("a, input") || (focused.closest("button") && !focused.closest(".keypad"))) {
        return;
      }
      if (event.key >= "0" && event.key <= "9" && pin.length < LONGEST_PIN) {
        pin += event.key;
        say("", false);
        showPin();
      } else if (event.key === "Backspace") {
        pin = pin.slice(0, -1);
        showPin();
      } else if (event.key === "Enter") {
        form.requestSubmit();
      } else {
        return;
      }
      event.preventDefault();
    });
  }

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    if (sending || credential() === "") {
      return;
    }
    busy(true);
    say(CHECKING, false);  // the check can take a while: Argon2, and the delays of 7.4
    var body = new URLSearchParams();
    if (form.elements.account) {
      body.set("account", form.elements.account.value);
    }
    body.set("credential", credential());
    var headers = { "Content-Type": "application/x-www-form-urlencoded" };
    if (tokenTag) {
      headers["X-CSRF-Token"] = tokenTag.content;
    }
    fetch(form.action, { method: "POST", headers: headers, body: body, credentials: "same-origin" })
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
        if (outcome === "sign_in" || outcome === "forbidden") {
          // No session any more, or this page's token is out of date (another tab): start afresh.
          window.location.reload();
          return;
        }
        busy(false);
        clearCredential();
        say(WORDS[outcome] || WORDS.failed, true);
      })
      .catch(function () {
        busy(false);
        clearCredential();
        say(WORDS.failed, true);
      });
  });
})();
