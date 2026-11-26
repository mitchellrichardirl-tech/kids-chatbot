// On every page: a page that the browser brings back from its back-forward cache
// reloads itself (ARCHITECTURE.md 7.5), so that "Back" after "Switch person" never
// shows the previous child's pages.
window.addEventListener("pageshow", function (event) {
  if (event.persisted) {
    window.location.reload();
  }
});
