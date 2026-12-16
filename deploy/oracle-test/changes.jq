# GitHub compare API 응답(.commits)에서 알림용 "변경 내역" 본문을 만든다(운영 배포 알림, #165).
# 앱 웹 정식 배포 알림과 같은 규칙: 머지 커밋은 빼고 제목(첫 줄)만, 제목은 150자, 전체는 900자(Discord 필드 상한 1024자 아래).
# 넘치면 마지막 줄에 "- 외 N건"으로 남은 건수를 적는다(조용히 잘리면 배포 누락처럼 보임).
def trim($n): if length > $n then .[0:$n] + "…" else . end;
[(.commits // [])[] | select((.parents | length) <= 1) | .commit.message | split("\n")[0] | trim(150)] as $subjects
| if ($subjects | length) == 0 then "변경 내역 없음"
  else
    ($subjects | map("- " + .) | join("\n")) as $all
    | if ($all | length) <= 900 then $all
      else
        (900 - ("- 외 \($subjects | length)건\n" | length)) as $budget
        | reduce $subjects[] as $s ({out: [], used: 0, full: false};
            if .full then .
            elif .used + ("- " + $s | length) + 1 <= $budget then .out += ["- " + $s] | .used += ("- " + $s | length) + 1
            else .full = true end)
        | (.out | join("\n")) + "\n- 외 \(($subjects | length) - (.out | length))건"
      end
  end
