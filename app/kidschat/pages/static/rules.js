// The rules for a new PIN or password, as the page checks them while the person types
// (ARCHITECTURE.md 7.4, "Rules shown before typing"). This file says the same as
// app/kidschat/accounts/credentials.py, which is what the server checks on saving;
// tests/unit/test_rules_agree.py runs both on thousands of PINs and passwords
// and fails if they ever differ. The two lists of common PINs and passwords are the
// server's own files, fetched from /lists.
//
// kidschatRules.check(kind, value, lists) gives the identifiers of the rules that are
// not met, in the server's order. kind is "pin" or "password"; lists is
// { pins: Set, passwords: Set } (see kidschatRules.readList).
var kidschatRules = (function () {
  "use strict";

  var PIN_MIN = 4;
  var PIN_MAX = 8;
  var PASSWORD_MIN = 8;
  var PASSWORD_MAX = 256;
  var KEYPAD_COLUMNS = { "2580": true, "0852": true };
  // What Python's str.strip() takes off (its "whitespace"), so that both sides trim alike.
  var SPACE = "\\t\\n\\x0b\\x0c\\r\\x1c-\\x1f \\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000";
  var AROUND = new RegExp("^[" + SPACE + "]+|[" + SPACE + "]+$", "g");

  function isDigits(value) {
    return /^[0-9]+$/.test(value);
  }

  // Up or down by one at every step, wrapping between 9 and 0; or the keypad column.
  function isSimpleSequence(digits) {
    if (KEYPAD_COLUMNS[digits]) {
      return true;
    }
    if (digits.length < 2) {
      return false;
    }
    var up = true;
    var down = true;
    for (var i = 1; i < digits.length; i += 1) {
      var step = (Number(digits[i]) - Number(digits[i - 1]) + 10) % 10;
      up = up && step === 1;
      down = down && step === 9;
    }
    return up || down;
  }

  function checkPin(value, lists) {
    var failed = [];
    var digits = isDigits(value);
    if (!(digits && value.length >= PIN_MIN && value.length <= PIN_MAX)) {
      failed.push("pin_form");
    }
    if (digits) {
      if (new Set(value).size === 1) {
        failed.push("pin_not_all_same");
      }
      if (isSimpleSequence(value)) {
        failed.push("pin_not_a_pattern");
      }
      if (lists.pins.has(value)) {
        failed.push("pin_not_common");
      }
    }
    return failed;
  }

  // A unit of 1 to 4 characters repeated to fill the text (the last repeat may be cut).
  function isRepeatedUnit(characters) {
    for (var size = 1; size <= 4; size += 1) {
      if (characters.length < 2 * size) {
        continue;
      }
      var repeats = true;
      for (var i = size; i < characters.length; i += 1) {
        if (characters[i] !== characters[i % size]) {
          repeats = false;
          break;
        }
      }
      if (repeats) {
        return true;
      }
    }
    return false;
  }

  // A run of digits (wrapping) or of the letters a to z, up or down by one at each step.
  function isRun(value, characters) {
    if (characters.length < 2) {
      return false;
    }
    if (isDigits(value)) {
      return isSimpleSequence(value);
    }
    if (/^[a-z]+$/.test(value)) {
      var up = true;
      var down = true;
      for (var i = 1; i < value.length; i += 1) {
        var step = value.charCodeAt(i) - value.charCodeAt(i - 1);
        up = up && step === 1;
        down = down && step === -1;
      }
      return up || down;
    }
    return false;
  }

  function isTooEasy(normalised, lists) {
    var value = normalised.replace(AROUND, "").toLowerCase();
    var characters = Array.from(value);
    return (
      value === "" ||
      lists.passwords.has(value) ||
      lists.pins.has(value) ||
      isRepeatedUnit(characters) ||
      isRun(value, characters)
    );
  }

  function checkPassword(value, lists) {
    var normalised = value.normalize("NFC");
    var length = Array.from(normalised).length;  // characters, not UTF-16 units
    var failed = [];
    if (length < PASSWORD_MIN) {
      failed.push("password_length");
    }
    if (length > PASSWORD_MAX) {
      failed.push("password_not_too_long");
    }
    if (isTooEasy(normalised, lists)) {
      failed.push("password_not_common");
    }
    return failed;
  }

  function check(kind, value, lists) {
    return kind === "pin" ? checkPin(value, lists) : checkPassword(value, lists);
  }

  // Whether a new PIN or password is the one it replaces (the same once normalised).
  function same(first, second) {
    return first.normalize("NFC") === second.normalize("NFC");
  }

  // A list file as the server reads it: one entry a line (a line ends where Python's
  // splitlines() ends one); blank lines and lines beginning "#" are skipped.
  function readList(text) {
    var entries = new Set();
    text.split(/\r\n|[\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]/).forEach(function (line) {
      if (line && line[0] !== "#") {
        entries.add(line);
      }
    });
    return entries;
  }

  return { check: check, same: same, readList: readList };
})();
