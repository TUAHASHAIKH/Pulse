const express = require("express");
const Post = require("../models/Post");
const Author = require("../models/Author");

const router = express.Router();

router.get("/feed", async (req, res) => {
  const posts = await Post.find({ published: true }).sort({ createdAt: -1 }).limit(50);
  const items = [];
  for (const post of posts) {
    const author = await Author.findById(post.authorId);
    items.push({ id: post.id, title: post.title, author: author ? author.name : "unknown" });
  }
  res.json(items);
});

module.exports = router;
