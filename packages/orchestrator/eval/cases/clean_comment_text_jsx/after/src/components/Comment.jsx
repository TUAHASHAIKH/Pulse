import React from "react";

export default function Comment({ comment, onReply }) {
  return (
    <article className="comment">
      <header>
        <strong>{comment.author.name}</strong>
        <time dateTime={comment.createdAt}>{new Date(comment.createdAt).toLocaleDateString()}</time>
      </header>
      <p className="comment-body">{comment.body}</p>
      <button type="button" onClick={() => onReply(comment.id)}>
        Reply
      </button>
    </article>
  );
}
