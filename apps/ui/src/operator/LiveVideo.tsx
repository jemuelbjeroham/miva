/**
 * A multiviewer source's live picture + sound (HLS from the multiviewer, a few seconds behind).
 * Muted unless `audible` (the operator's selected tile: audio follows selection, as on a monitoring desk).
 * Safari plays HLS natively; elsewhere hls.js is loaded on first use. If neither can, the tile keeps its placeholder.
 */
import { useEffect, useRef } from "react";

export function LiveVideo({ src, audible }: { src: string; audible: boolean }) {
  const ref = useRef<HTMLVideoElement>(null);

  useEffect(() => {
    const video = ref.current;
    if (!video) return;
    let destroy = () => {};
    let cancelled = false;
    const play = () => void video.play?.()?.catch(() => {}); // autoplay can be refused until the first click
    if (video.canPlayType?.("application/vnd.apple.mpegurl")) {
      video.src = src;
      play();
      destroy = () => video.removeAttribute("src");
    } else {
      void import("hls.js")
        .then(({ default: Hls }) => {
          if (cancelled || !Hls.isSupported()) return;
          const hls = new Hls({ liveSyncDurationCount: 2, maxLiveSyncPlaybackRate: 1.2, enableWorker: true });
          hls.on(Hls.Events.ERROR, (_e, data) => {
            if (data.fatal && data.type === Hls.ErrorTypes.NETWORK_ERROR) hls.startLoad(); // multiviewer restarted
            else if (data.fatal) hls.recoverMediaError();
          });
          hls.loadSource(src);
          hls.attachMedia(video);
          play();
          destroy = () => hls.destroy();
        })
        .catch(() => {});
    }
    return () => {
      cancelled = true;
      destroy();
    };
  }, [src]);

  useEffect(() => {
    if (ref.current) ref.current.muted = !audible;
  }, [audible]);

  return <video ref={ref} className="tile-img tile-video" muted={!audible} autoPlay playsInline aria-hidden />;
}
