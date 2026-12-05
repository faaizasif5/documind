const MIN_CHARS_PER_MS = 0.12;
const CATCH_UP_MS = 250;
const FINISH_MS = 300;

function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    window.matchMedia?.("(prefers-reduced-motion: reduce)").matches === true
  );
}

export class TextPacer {
  private queue = "";
  private frame: number | null = null;
  private lastTime: number | null = null;
  private finished = false;
  private finishRate = MIN_CHARS_PER_MS;
  private resolveDrained: (() => void) | null = null;
  private readonly immediate = prefersReducedMotion();

  constructor(private readonly reveal: (text: string) => void) {}

  push(text: string): void {
    if (!text) {
      return;
    }
    if (this.immediate || document.hidden) {
      this.flush();
      this.reveal(text);
      return;
    }
    this.queue += text;
    this.schedule();
  }

  finish(): Promise<void> {
    this.finished = true;
    this.finishRate = Math.max(MIN_CHARS_PER_MS, this.queue.length / FINISH_MS);
    if (!this.queue || document.hidden) {
      this.flush();
      return Promise.resolve();
    }
    return new Promise((resolve) => {
      this.resolveDrained = resolve;
      this.schedule();
    });
  }

  flush(): void {
    this.stopFrames();
    if (this.queue) {
      const rest = this.queue;
      this.queue = "";
      this.reveal(rest);
    }
    this.settle();
  }

  cancel(): void {
    this.stopFrames();
    this.queue = "";
    this.settle();
  }

  private schedule(): void {
    if (this.frame === null) {
      this.frame = requestAnimationFrame(this.tick);
    }
  }

  private stopFrames(): void {
    if (this.frame !== null) {
      cancelAnimationFrame(this.frame);
      this.frame = null;
    }
    this.lastTime = null;
  }

  private settle(): void {
    if (this.resolveDrained) {
      const resolve = this.resolveDrained;
      this.resolveDrained = null;
      resolve();
    }
  }

  private tick = (time: number): void => {
    this.frame = null;
    const elapsed = this.lastTime === null ? 16 : Math.min(time - this.lastTime, 100);
    this.lastTime = time;

    let count = Math.ceil(
      this.finished
        ? elapsed * this.finishRate
        : Math.max(elapsed * MIN_CHARS_PER_MS, (this.queue.length * elapsed) / CATCH_UP_MS),
    );
    const code = this.queue.charCodeAt(count - 1);
    if (code >= 0xd800 && code <= 0xdbff) {
      count += 1;
    }
    const piece = this.queue.slice(0, count);
    this.queue = this.queue.slice(count);
    this.reveal(piece);

    if (this.queue) {
      this.schedule();
    } else {
      this.lastTime = null;
      if (this.finished) {
        this.settle();
      }
    }
  };
}
