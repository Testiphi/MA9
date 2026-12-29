package com.ma9.host.input;

interface ITouchInjectorService {
    boolean ping() = 1;
    int getUid() = 2;
    boolean tap(int x, int y, int contact) = 3;
    boolean swipe(int x1, int y1, int x2, int y2, int durationMs, int contact) = 4;
    boolean touchDown(int x, int y, int contact) = 5;
    boolean touchMove(int x, int y, int contact) = 6;
    boolean touchUp(int contact) = 7;
    void releaseAll() = 8;
    String inspectCurrentGame() = 9;
    // Reserved for compatibility with earlier clients. Both return false.
    boolean closeCurrentGame() = 10;
    boolean reopenSameGame() = 11;
    boolean launchGame(String pkg) = 12;
    @nullable String startupWindow() = 13;
    void destroy() = 16777114;
}
