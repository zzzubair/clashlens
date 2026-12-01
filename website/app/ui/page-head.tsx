import type { ReactNode } from "react";
import { Link } from "react-router";
import { Sky } from "./sky";

/** The header every form page shares, on the same straight sky band as the
 *  other inner pages: an optional way back, the title, a line under it. */
export function PageHead({
  title,
  lede,
  back,
  children,
}: {
  title: ReactNode;
  lede?: ReactNode;
  back?: { to: string; label: string };
  children?: ReactNode;
}) {
  return (
    <Sky>
      <header className="wrap ph">
        {back ? (
          <Link className="crumbs" to={back.to}>
            {back.label}
          </Link>
        ) : null}
        <h1 className="t-display">{title}</h1>
        {lede ? <p className="lede ph-lede">{lede}</p> : null}
        {children}
      </header>
    </Sky>
  );
}
