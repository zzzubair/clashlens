import type { ReactNode } from "react";
import { Link } from "react-router";

/** The plain header every form page shares: an optional way back, the title, a line under it.
 *  The sky and its dithered edge belong to the main pages only. */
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
  );
}
