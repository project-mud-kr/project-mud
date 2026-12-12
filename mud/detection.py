# 미끼 감지 확률식. 공개 화면도 쓰므로 무거운 계산 묶음 없이 불러올 수 있어야 한다.
def detection_probability(m, u, d):
    return 1 - (1 - d) ** (m * u)
