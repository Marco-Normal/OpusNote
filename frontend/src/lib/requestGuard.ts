/**
 * Guards async reads against out-of-order responses.
 *
 * Each request claims a monotonically increasing token with `next()`. When it
 * resolves, `isCurrent(token)` tells the caller whether a newer request or an
 * explicit `invalidate()` has superseded it so stale responses cannot overwrite
 * newer state.
 */
export class LatestRequest {
  private latest = 0;

  next(): number {
    this.latest += 1;
    return this.latest;
  }

  isCurrent(token: number): boolean {
    return token === this.latest;
  }

  invalidate(): void {
    this.latest += 1;
  }
}
