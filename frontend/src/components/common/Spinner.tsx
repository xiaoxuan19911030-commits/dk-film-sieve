import { IconSpinner } from '../Icons';

interface SpinnerProps {
  size?: number;
  className?: string;
}

export function Spinner({ size = 20, className }: SpinnerProps) {
  return (
    <span className={`spinner${className ? ` ${className}` : ''}`} role="status" aria-label="加载中">
      <IconSpinner size={size} />
    </span>
  );
}
