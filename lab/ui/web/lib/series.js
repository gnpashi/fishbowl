// How N more runs of an experiment are run.
export const SERIES_MODES = [
  ["parallel", "all at once"],
  ["sequential", "one after another"],
  ["generations", "as generations: each starts from the previous one's files"],
  ["generations:best", "as generations: everyone starts from the best scorer's files"],
];

export function seriesBody(repetitions, modeValue) {
  const [mode, inherit] = modeValue.split(":");
  return { repetitions, mode, ...(inherit ? { inherit } : {}) };
}
