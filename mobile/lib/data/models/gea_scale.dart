class GeaGradeInfo {
  const GeaGradeInfo({
    required this.grade,
    required this.labelEn,
    required this.labelId,
    required this.description,
  });

  final int grade;
  final String labelEn;
  final String labelId;
  final String description;
}

/// Tingkat keparahan 0-4: 0 = Clear-Skin Gate, 1-4 = kelas ACNE04
/// (mild..very severe). Ini bukan skala klinis IGA/GEA.
abstract final class GeaScale {
  static const List<GeaGradeInfo> grades = [
    GeaGradeInfo(
      grade: 0,
      labelEn: 'Clear',
      labelId: 'Bersih',
      description: 'Tidak terdeteksi jerawat meradang pada foto.',
    ),
    GeaGradeInfo(
      grade: 1,
      labelEn: 'Mild',
      labelId: 'Ringan',
      description: 'Ringan; jerawat meradang berjumlah sedikit.',
    ),
    GeaGradeInfo(
      grade: 2,
      labelEn: 'Moderate',
      labelId: 'Sedang',
      description: 'Sedang; jerawat meradang cukup banyak.',
    ),
    GeaGradeInfo(
      grade: 3,
      labelEn: 'Severe',
      labelId: 'Berat',
      description:
          'Berat; jerawat meradang banyak. Disarankan konsultasi ke dokter kulit.',
    ),
    GeaGradeInfo(
      grade: 4,
      labelEn: 'Very severe',
      labelId: 'Sangat berat',
      description:
          'Sangat berat; jerawat meradang sangat banyak. Segera konsultasi ke dokter kulit.',
    ),
  ];

  static GeaGradeInfo byGrade(int grade) {
    final clamped = grade.clamp(0, 4);
    return grades[clamped];
  }
}
