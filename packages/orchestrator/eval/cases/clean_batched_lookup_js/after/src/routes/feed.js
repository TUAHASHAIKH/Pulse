const express = require("express");
const Post = require("../models/Post");
const Author = require("../models/Author");

const router = express.Router();

router.get("/feed", async (req, res) => {
  const posts = await Post.find({ published: true }).sort({ createdAt: -1 }).limit(50);
  const authorIds = [...new Set(posts.map((p) => String(p.authorId)))];
  const authors = await Author.find({ _id: { $in: authorIds } }, "name");
  const names = new Map(authors.map((a) => [String(a._id), a.name]));
  const items = posts.map((post) => ({
    id: post.id,
    title: post.title,
    author: names.get(String(post.authorId)) || "unknown",
  }));
  res.json(items);
});

module.exports = router;
