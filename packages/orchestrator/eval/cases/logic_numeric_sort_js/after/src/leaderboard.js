function topScores(players, n = 10) {
  const scores = players.map((p) => p.score);
  scores.sort();
  scores.reverse();
  return scores.slice(0, n);
}

module.exports = { topScores };
