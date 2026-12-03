import React from 'react';
import { Link } from 'react-router-dom';

export default function NotFoundPage() {
  return (
    <div className="card" style={{ textAlign: 'center', padding: 36 }}>
      <h1 style={{ fontSize: 20, fontWeight: 700, marginBottom: 8 }}>Route Not Found</h1>
      <p style={{ color: 'var(--text-secondary)', marginBottom: 16 }}>
        The requested RepoTask Forge view does not exist.
      </p>
      <Link to="/dashboard" className="btn btn-primary">
        Return to Dashboard
      </Link>
    </div>
  );
}
