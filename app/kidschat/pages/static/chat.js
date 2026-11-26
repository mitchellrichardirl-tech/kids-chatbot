// The chat page (ARCHITECTURE.md 4.7): sends the child's message, then asks once a
// second how far the answer has got and shows "Thinking…", "You're next…" or
// "Writing…" until the whole answer arrives (kidschat.pages.chat). The child's own words
// are put on the page as text; an answer arrives from the server already formatted and
// made safe (7.6, kidschat.pages.formatting). Nothing is kept on the device (3.3).
(function () {
  "use strict";

  var messages = document.getElementById("messages");
  var composer = document.getElementById("composer");
  if (!messages || !composer) {
    return;
  }
  var box = document.getElementById("text");
  var send = document.getElementById("send");
  var token = document.querySelector('meta[name="csrf"]').content;
  var wentWrong = messages.dataset.wentWrong;
  var expected = Number(messages.dataset.expected) || 200;
  var ASK_EVERY_MS = 1000;
  var ASK_LIMIT_MS = 10000;   // an ask that gets no answer in this time has failed
  var SEND_LIMIT_MS = 30000;
  // The answer is written and stored whether or not the page can reach the app, so a
  // break in the wifi, or a screen that was locked, is waited out: two minutes of asks
  // without an answer before the page gives up.
  var GIVE_UP_AFTER_MS = 120000;
  var SAY_SO_AFTER_MS = 3000;
  var CHECK_SESSION_EVERY_MS = 60000;
  var touch = window.matchMedia && window.matchMedia("(pointer: coarse)").matches;
  var waitingFor = 0;  // answers on their way

  function toBottom() {
    messages.scrollTop = messages.scrollHeight;
  }

  // Show a bubble from its first line; if it fits, show the end of the chat.
  function showFrom(where) {
    if (where.offsetHeight > messages.clientHeight) {
      messages.scrollTop = where.offsetTop - messages.offsetTop - 8;
    } else {
      toBottom();
    }
  }

  // fetch with a time limit: a request that never gets an answer must not leave the
  // page waiting for ever.
  function fetchWithin(ms, address, options) {
    var stop = new AbortController();
    var timer = window.setTimeout(function () {
      stop.abort();
    }, ms);
    options.signal = stop.signal;
    options.credentials = "same-origin";
    return fetch(address, options).finally(function () {
      window.clearTimeout(timer);
    });
  }

  function bubble(classes, text) {
    var hello = messages.querySelector(".hello");
    if (hello) {
      hello.remove();
    }
    var made = document.createElement("div");
    made.className = "bubble " + classes;
    if (text) {
      made.textContent = text;
    }
    messages.appendChild(made);
    toBottom();
    return made;
  }

  function waitingBubble() {
    var made = bubble("reply waiting", "");
    var status = document.createElement("span");
    status.className = "status";
    status.textContent = "Thinking…";
    made.appendChild(status);
    return made;
  }

  function busy(change) {
    waitingFor += change;
    send.disabled = waitingFor > 0;
  }

  function showStage(where, answer) {
    var status = where.querySelector(".status");
    var bar = where.querySelector("progress");
    if (answer.stage === "writing" && answer.pieces > 0) {
      status.textContent = "Writing…";
      if (!bar) {
        bar = document.createElement("progress");
        bar.max = expected;
        bar.setAttribute("aria-label", "How far the answer has got");
        where.appendChild(bar);
      }
      // Never quite full: how long the answer will be is not known.
      bar.value = Math.min(answer.pieces, expected * 0.95);
    } else if (answer.ahead === 1) {
      status.textContent = "You're next…";
    } else if (answer.ahead > 1) {
      status.textContent = "Waiting for your turn…";
    } else {
      status.textContent = "Thinking…";
    }
  }

  function finish(where, classes, fill) {
    where.className = "bubble " + classes;
    where.removeAttribute("data-answer");
    where.textContent = "";
    fill(where);
    busy(-1);
    showFrom(where);  // a long answer is read from the top
    if (!touch) {
      box.focus();
    }
  }

  function showReply(where, reply) {
    finish(where, "reply", function (into) {
      into.innerHTML = reply.html;  // formatted and made safe by the server (7.6)
    });
  }

  function showFailure(where, text) {
    finish(where, "reply failed", function (into) {
      into.textContent = text || wentWrong;
    });
  }

  // Not signed in any more (401): go where that is put right. A token out of date
  // (403, another tab signed in again): the page is loaded afresh.
  function leaveIfSignedOut(status, answer) {
    if (status === 401) {
      var to = { credential: "/again", change: "/change" }[answer.outcome] || "/";
      window.location.assign(to);
      return true;
    }
    if (status === 403) {
      window.location.reload();
      return true;
    }
    return false;
  }

  function readJson(response) {
    return response.json().then(function (answer) {
      return { status: response.status, answer: answer };
    }, function () {
      return { status: response.status, answer: {} };
    });
  }

  // failingSince: when the asks began to go unanswered (0 while they are answered).
  function ask(conversation, answerId, where, failingSince) {
    var address = "/chat/conversations/" + conversation + "/answers/" + answerId;
    function again(since) {
      var failingFor = since ? Date.now() - since : 0;
      if (failingFor >= GIVE_UP_AFTER_MS) {
        showFailure(where, wentWrong);
        return;
      }
      if (failingFor >= SAY_SO_AFTER_MS) {
        where.querySelector(".status").textContent = "Trying to reach the chatbot…";
      }
      window.setTimeout(function () {
        ask(conversation, answerId, where, since);
      }, ASK_EVERY_MS);
    }
    fetchWithin(ASK_LIMIT_MS, address, { headers: { Accept: "application/json" } })
      .then(readJson)
      .then(function (result) {
        var answer = result.answer;
        if (leaveIfSignedOut(result.status, answer)) {
          return;
        }
        if (answer.stage === "done" && answer.reply) {
          showReply(where, answer.reply);
        } else if (answer.stage === "failed") {
          showFailure(where, answer.text);
        } else if (result.status === 200 && (answer.stage === "waiting" || answer.stage === "writing")) {
          showStage(where, answer);
          again(0);
        } else {
          again(failingSince || Date.now());
        }
      })
      .catch(function () {
        again(failingSince || Date.now());
      });
  }

  composer.addEventListener("submit", function (event) {
    event.preventDefault();
    var text = box.value;
    if (waitingFor > 0 || text.trim() === "") {
      return;
    }
    // What is left of a message that could not be sent goes when the next one is sent.
    Array.prototype.forEach.call(messages.querySelectorAll(".unsent"), function (old) {
      old.remove();
    });
    var mine = bubble("mine", text);
    var where = waitingBubble();
    busy(1);
    box.value = "";
    box.style.height = "auto";
    // Not taken by the app: the words go back into the box, before anything typed since.
    function notSent(words) {
      mine.remove();
      showFailure(where, words);
      where.classList.add("unsent");
      box.value = box.value ? text + "\n" + box.value : text;
    }
    var body = new URLSearchParams();
    body.set("text", text);
    var conversation = messages.dataset.conversation;
    if (conversation) {
      body.set("conversation", conversation);
    }
    fetchWithin(SEND_LIMIT_MS, composer.action, {
      method: "POST",
      headers: {
        "Content-Type": "application/x-www-form-urlencoded",
        "X-CSRF-Token": token,
        Accept: "application/json"
      },
      body: body
    })
      .then(readJson)
      .then(function (result) {
        var answer = result.answer;
        if (leaveIfSignedOut(result.status, answer)) {
          return;
        }
        if (result.status !== 200 || !answer.conversation) {
          notSent(answer.text);
          return;
        }
        if (conversation && answer.conversation !== conversation) {
          // The conversation could not be added to any more (5.4): a new one was
          // started, and the page shows that one.
          window.location.assign("/chat");
          return;
        }
        messages.dataset.conversation = answer.conversation;
        if (window.location.pathname !== "/chat") {
          window.history.replaceState(null, "", "/chat");
        }
        if (answer.outcome === "replied" && answer.reply) {
          showReply(where, answer.reply);
        } else {
          where.dataset.answer = answer.answer;
          ask(answer.conversation, answer.answer, where, 0);
        }
      })
      .catch(function () {
        notSent(wentWrong);
      });
  });

  // The box grows with what is typed, up to the height the style sheet allows.
  box.addEventListener("input", function () {
    box.style.height = "auto";
    box.style.height = box.scrollHeight + 4 + "px";
  });

  // Enter sends, Shift+Enter starts a new line; on a touch screen Enter is a new line
  // and the Send button sends.
  box.addEventListener("keydown", function (event) {
    if (event.key === "Enter" && !event.shiftKey && !touch && !event.isComposing) {
      event.preventDefault();
      composer.requestSubmit();
    }
  });

  // After half an hour without use the PIN is asked for again (3.3, 7.5). The page
  // finds out by asking, which is not itself use: every minute, and whenever it comes
  // back into view, so that it goes there before anything is typed that would be lost.
  function stillSignedIn() {
    fetchWithin(ASK_LIMIT_MS, "/session/state", { headers: { Accept: "application/json" } })
      .then(readJson)
      .then(function (result) {
        leaveIfSignedOut(result.status, result.answer);
      })
      .catch(function () {});  // no answer: nothing is known, nothing is done
  }
  window.setInterval(stillSignedIn, CHECK_SESSION_EVERY_MS);
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible") {
      stillSignedIn();
    }
  });

  // An answer that was on its way when the page was loaded: go on asking about it.
  Array.prototype.forEach.call(messages.querySelectorAll(".waiting[data-answer]"), function (where) {
    busy(1);
    ask(messages.dataset.conversation, where.dataset.answer, where, 0);
  });
  var last = messages.querySelector(".bubble:last-child");
  if (last) {
    showFrom(last);
  }
  if (!touch) {
    box.focus();
  }
})();
