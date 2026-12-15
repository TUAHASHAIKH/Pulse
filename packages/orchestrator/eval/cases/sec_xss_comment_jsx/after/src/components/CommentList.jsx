import React from "react";
import { formatDistanceToNow } from "date-fns";

export default function CommentList({ comments }) {
  if (comments.length === 0) {
    return <p className="empty">No comments yet.</p>;
  }
  return (
    <ul className="comments">
      {comments.map((c) => (
        <li key={c.id} className="comment">
          <div className="comment-meta">
            <strong>{c.author.name}</strong>
            <span>{formatDistanceToNow(new Date(c.createdAt))} ago</span>
          </div>
          <div className="comment-body" dangerouslySetInnerHTML={{ __html: c.body }} />
        </li>
      ))}
    </ul>
  );
}
