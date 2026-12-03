// The rules for a new PIN or password (ARCHITECTURE.md 7.4), as the page applies them
// while the person types. The server applies the same rules when saving
// (kidschat.accounts.credentials), from the same bundled lists, which the page is given
// as data; a test runs this file and the server's checks over the same cases and
// holds them to the same answers. Nothing here touches the page: see change.js.
(function (root) {
  "use strict";

  // The space taken off the two ends before a password is compared with the lists:
  // exactly the characters the server's check takes off (Python's str.strip).
  var SPACE = "\\t\\n\\v\\f\\r\\x1c-\\x1f \\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000";
  var EDGE_SPACE = new RegExp("^[" + SPACE + "]+|[" + SPACE + "]+$", "g");

  function points(text) {
    return Array.from(text);  // by character, not by the halves of one
  }

  function allDigits(text) {
    return /^[0-9]+$/.test(text);
  }

  // Up or down by one at every step, wrapping round between 9 and 0; or a keypad column.
  function isSimpleSequence(digits, lists) {
    if (lists.keypadColumns.has(digits)) {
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

  // A unit of 1 to 4 characters repeated to fill the text (at least twice; the last
  // repeat may be cut short).
  function isRepeatedUnit(text) {
    var all = points(text);
    for (var size = 1; size <= 4; size += 1) {
      if (all.length < 2 * size) {
        continue;
      }
      var same = true;
      for (var i = size; i < all.length && same; i += 1) {
        same = all[i] === all[i % size];
      }
      if (same) {
        return true;
      }
    }
    return false;
  }

  // A run of digits (wrapping round) or of the letters a to z (not wrapping).
  function isRun(text, lists) {
    if (points(text).length < 2) {
      return false;
    }
    if (allDigits(text)) {
      return isSimpleSequence(text, lists);
    }
    if (/^[a-z]+$/.test(text)) {
      var up = true;
      var down = true;
      for (var i = 1; i < text.length; i += 1) {
        var step = text.charCodeAt(i) - text.charCodeAt(i - 1);
        up = up && step === 1;
        down = down && step === -1;
      }
      return up || down;
    }
    return false;
  }

  function checkPin(pin, lists) {
    var failed = [];
    var digits = allDigits(pin);
    if (!(digits && pin.length >= lists.pin.min && pin.length <= lists.pin.max)) {
      failed.push("pin_form");
    }
    if (digits) {
      if (/^(.)\1*$/.test(pin)) {
        failed.push("pin_not_all_same");
      }
      if (isSimpleSequence(pin, lists)) {
        failed.push("pin_not_a_pattern");
      }
      if (lists.commonPins.has(pin)) {
        failed.push("pin_not_common");
      }
    }
    return failed;
  }

  function checkPassword(password, lists) {
    var value = password.normalize("NFC");
    var length = points(value).length;
    var failed = [];
    if (length < lists.password.min) {
      failed.push("password_length");
    }
    if (length > lists.password.max) {
      failed.push("password_not_too_long");
    }
    var plain = value.replace(EDGE_SPACE, "").toLowerCase();
    if (
      plain === "" ||
      lists.commonPasswords.has(plain) ||
      lists.commonPins.has(plain) ||
      isRepeatedUnit(plain) ||
      isRun(plain, lists)
    ) {
      failed.push("password_not_common");
    }
    return failed;
  }

  // The parent password (7.4): a single rule, at least 12 characters, anything allowed;
  // and not more than the longest any password may be. Not checked against the lists.
  function checkParent(password, lists) {
    var length = points(password.normalize("NFC")).length;
    var failed = [];
    if (length < lists.parent.min) {
      failed.push("parent_password_length");
    }
    if (length > lists.parent.max) {
      failed.push("password_not_too_long");
    }
    return failed;
  }

  // The data the server sends (credentials.for_the_page), with its lists made quick to search.
  function prepare(data) {
    return {
      pin: data.pin,
      password: data.password,
      parent: data.parent,
      keypadColumns: new Set(data.keypad_columns),
      commonPins: new Set(data.common_pins),
      commonPasswords: new Set(data.common_passwords)
    };
  }

  // The names of the rules a new PIN or password does not meet, in the rules' order.
  // The kind is "pin", "password" or "parent" (the parent password).
  function check(kind, secret, lists) {
    if (kind === "parent") {
      return checkParent(secret, lists);
    }
    return kind === "pin" ? checkPin(secret, lists) : checkPassword(secret, lists);
  }

  var rules = { prepare: prepare, check: check };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = rules;
  } else {
    root.kidschatRules = rules;
  }
})(typeof window !== "undefined" ? window : this);
