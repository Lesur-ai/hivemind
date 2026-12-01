// The full browser lane has extra headroom for busy runners. Keep local
// runs and other workflows on the original deadlines.
export function playwrightTimeout(milliseconds) {
    return process.env.HM_PLAYWRIGHT_FULL_CI === '1' ? Math.ceil(milliseconds * 1.5) : milliseconds;
}
