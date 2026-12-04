"use strict";

// This demonstration intentionally uses only page memory. No app/API connection.
(() => {
  const demo = document.querySelector("#demo");
  const rows = [...demo.querySelectorAll(".lyric-row")];
  const choices = [...demo.querySelectorAll("[data-voice]")];
  const labels = { one: "Singer 1", two: "Singer 2", both: "Both singers", none: "Unassigned" };
  const classes = { one: "singer-one", two: "singer-two", both: "shared", none: "unassigned" };
  const initial = rows.map(row => row.dataset.assignment);
  const status = demo.querySelector("#demo-status");
  const instruction = demo.querySelector("#sample-instruction");
  const arrange = demo.querySelector("#arrange-mode");
  const perform = demo.querySelector("#perform-mode");
  let selected = "one";

  function announce(message) {
    status.textContent = message;
  }

  function setChoice(voice) {
    selected = voice;
    choices.forEach(choice => choice.setAttribute("aria-pressed", String(choice.dataset.voice === voice)));
    instruction.textContent = `${labels[voice]} selected. Tap a line or assign a section.`;
  }

  function assign(row, voice) {
    row.classList.remove(...Object.values(classes));
    row.classList.add(classes[voice]);
    row.dataset.assignment = voice;
    row.querySelectorAll(".voice-tag").forEach(tag => { tag.textContent = labels[voice]; });
    const index = rows.indexOf(row) + 1;
    const text = row.querySelector(".line-text").textContent;
    row.querySelector(".lyric-line").setAttribute("aria-label", `Line ${index}: ${text}. Assigned to ${labels[voice]}.`);
  }

  function setPerformance(active) {
    demo.classList.toggle("is-performance", active);
    arrange.setAttribute("aria-pressed", String(!active));
    perform.setAttribute("aria-pressed", String(active));
    rows.forEach(row => {
      row.querySelector(".lyric-line").hidden = active;
      row.querySelector(".performance-line").hidden = !active;
    });
    if (active) {
      instruction.textContent = "Performance preview. Larger words, fewer controls. Switch to Arrange to change voices.";
    } else {
      setChoice(selected);
    }
  }

  choices.forEach(choice => choice.addEventListener("click", () => {
    setChoice(choice.dataset.voice);
    announce(`${labels[selected]} selected. Choose a lyric line or a section.`);
  }));

  rows.forEach((row, index) => row.querySelector(".lyric-line").addEventListener("click", () => {
    assign(row, selected);
    announce(`Line ${index + 1} assigned to ${labels[selected]}. Sample only; not saved.`);
  }));

  demo.querySelectorAll(".section-assign").forEach(button => button.addEventListener("click", () => {
    rows.filter(row => row.dataset.section === button.dataset.section).forEach(row => assign(row, selected));
    announce(`${button.dataset.section === "verse" ? "Verse" : "Chorus"} assigned to ${labels[selected]}. Sample only; not saved.`);
  }));

  arrange.addEventListener("click", () => {
    setPerformance(false);
    announce("Arrange view. Choose a voice, then a line or section.");
  });
  perform.addEventListener("click", () => {
    setPerformance(true);
    announce("Performance preview. Assignments are unchanged. No autoscroll in this sample.");
  });
  demo.querySelector("#reset-demo").addEventListener("click", () => {
    rows.forEach((row, index) => assign(row, initial[index]));
    setChoice("one");
    setPerformance(false);
    announce("Sample reset. Singer 1 selected. Nothing was saved.");
  });
})();
