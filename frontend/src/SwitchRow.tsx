import { useId } from "react";

/** One setting that is on or off: its name, a line about it, and its switch. */
export function SwitchRow({
  name,
  about,
  on,
  onFlip,
  className,
}: {
  name: string;
  about: string;
  on: boolean;
  onFlip: () => void;
  className?: string;
}) {
  const id = useId();
  return (
    <div className={className ? `switch-row ${className}` : "switch-row"}>
      <div>
        <p id={`${id}-name`} className="switch-row-name">
          {name}
        </p>
        <p id={`${id}-about`} className="switch-row-about">
          {about}
        </p>
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={on}
        aria-labelledby={`${id}-name`}
        aria-describedby={`${id}-about`}
        className="switch tap-area"
        onClick={onFlip}
      >
        <span className="switch-track" aria-hidden="true" />
        {on ? "On" : "Off"}
      </button>
    </div>
  );
}
