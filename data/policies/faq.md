# Khắc phục lỗi · v1
`status: active` `audience: customer` `effective: 2026-01-01`

## faq#1
`sku: KB75` `symptom: double_type` `step: check_scope`
Khi KB75 gõ một lần ra hai ký tự, hãy kiểm tra lỗi xuất hiện trên một phím hay nhiều phím.

## faq#2
`sku: KB75` `symptom: double_type` `step: clean_switch` `scope: one`
Nếu KB75 chỉ gõ đúp ở một phím, hãy tháo keycap, thổi sạch bụi quanh switch rồi gõ thử lại.

## faq#3
`sku: KB75` `symptom: double_type` `step: swap_switch` `scope: one` `after: clean_switch`
Nếu đã vệ sinh mà phím trên KB75 vẫn gõ đúp, hãy đổi switch của phím đó với một phím đang bình thường để xem lỗi có đi theo switch không.

## faq#4
`sku: KB75` `symptom: double_type` `step: change_port` `scope: many`
Nếu KB75 gõ đúp ở nhiều phím, hãy cắm thẳng bàn phím vào một cổng USB khác trên máy tính, không qua hub.

## faq#5
`sku: KB68` `symptom: dead_key` `step: reseat_switch` `scope: one`
Nếu một phím trên KB68 không nhận, hãy tháo keycap và switch, kiểm tra chân switch có bị cong không, gắn lại rồi gõ thử.

## faq#6
`sku: KB68` `symptom: dead_key` `step: swap_switch` `scope: one` `after: reseat_switch`
Nếu đã gắn lại switch mà phím trên KB68 vẫn không nhận, hãy đổi switch đó với một phím đang bình thường để xem lỗi nằm ở switch hay ở bàn phím.

## faq#7
`sku: KB68` `symptom: dead_key` `step: swap_cable` `scope: many`
Nếu nhiều phím trên KB68 cùng không nhận, hãy thử một cáp USB-C khác có truyền dữ liệu.

## faq#8
`symptom: no_connect` `step: swap_cable`
Nếu máy tính không nhận bàn phím hoặc kết nối chập chờn, hãy thử một cáp USB-C khác có truyền dữ liệu.

## faq#9
`symptom: no_connect` `step: change_port` `after: swap_cable`
Nếu đổi cáp mà máy tính vẫn không nhận bàn phím, hãy cắm thẳng vào một cổng USB khác trên máy, không qua hub.
