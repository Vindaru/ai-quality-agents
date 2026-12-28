import { useEffect, useState } from "react";
import { Link, Route, Routes } from "react-router-dom";
import { api, type User } from "./api.ts";
import { NewRequest } from "./pages/NewRequest.tsx";
import { RequestDetail } from "./pages/RequestDetail.tsx";
import { RequestList } from "./pages/RequestList.tsx";

export function App() {
  const [user, setUser] = useState<User | null | undefined>(undefined);

  useEffect(() => {
    api<{ authenticated: boolean; user?: User }>("/auth/me")
      .then((me) => setUser(me.authenticated ? me.user! : null))
      .catch(() => setUser(null));
  }, []);

  async function signOut() {
    await fetch("/auth/logout", { method: "POST" });
    window.location.assign("/");
  }

  if (user === undefined) return <p aria-busy="true">Loading…</p>;

  return (
    <>
      <header className="topbar">
        <Link to="/" className="brand">CareFlow</Link>
        {user && (
          <nav aria-label="Account">
            <span data-testid="signed-in-user">{user.name}</span> · <span className="role">{user.role}</span>
            <button type="button" className="link" onClick={signOut}>Sign out</button>
          </nav>
        )}
      </header>
      <main>
        {!user ? (
          <section>
            <h1>Care requests made simple</h1>
            <p>Submit and track prior-authorization requests. All data in this demo is synthetic.</p>
            <a className="button" href="/auth/login">Sign in</a>
          </section>
        ) : (
          <Routes>
            <Route path="/" element={<RequestList user={user} />} />
            <Route path="/requests/new" element={<NewRequest />} />
            <Route path="/requests/:id" element={<RequestDetail user={user} />} />
            <Route path="*" element={<h1>Page not found</h1>} />
          </Routes>
        )}
      </main>
    </>
  );
}
