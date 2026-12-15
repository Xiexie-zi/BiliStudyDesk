"use strict";

document.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-cmd]");
  if (!button) return;
  const { cmd, id, item } = button.dataset;
  const target = Number(id);
  const child = item ? Number(item) : undefined;
  switch (cmd) {
    case "access":
      return openAccessSettings();
    case "model":
      return openModel();
    case "focus":
      return focusBatch(target);
    case "results":
      return openResults(target, child);
    case "skill":
      return openCourse(target, "skills");
    case "course":
      return openCourse(target, "batches");
    case "delete-course":
      return deleteCourse(target);
    case "unselect":
      state.pendingCourses.delete(target);
      return updatePickerStats();
    case "toggle":
      return toggleBatch(target);
    case "delete-batch":
      return removeBatch(target, child);
    case "retry":
    case "transcribe":
      return batchAction(target, "items/" + child + "/retry", { force_transcribe: cmd === "transcribe" });
    case "run":
    case "cancel":
    case "resume":
      return batchAction(target, cmd);
  }
});

bindSettings();
bindResults();
bindSkills();
bindBatches();
bindHome();
$("quickForm").disabled = true;
Promise.all([loadHealth(), loadSkills().then(refreshLists)])
  .then(loadSettings)
  .then(() => {
    $("modelForm").disabled = $("quickForm").disabled = Boolean(state.legacy);
    setSource(true, false);
    showTab(location.hash.slice(1) || "home", false);
  })
  .catch((err) => showToast(err.message));
