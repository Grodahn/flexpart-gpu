! ---------------------------------------------------------------------------
! Direct oracle for the FLEXPART 11.2 GRIB2 parameter dispatch (#332, #334).
!
! FLEXPART 11.2 moved the GRIB2 identification of every ECMWF reader
! (gridcheck_ecmwf, gridcheck_nest, readwind_ecmwf, readwind_nest) into
! windfields_mod::grib2_to_grib1_param. This driver calls that unmodified
! compiled routine for declared GRIB2 key tuples and records the GRIB1 code
! is6 that the readers dispatch on (-1: message ignored). It establishes which
! encodings of omega/etadot and of large-scale/convective precipitation the
! 11.2 readers admit. It performs no unit conversion: the 11.2 readers store
! the decoded value of an admitted precipitation message unscaled.
!
! Input (one tuple per line after the count):
!   <count>
!   <label> <discipline> <parameterCategory> <parameterNumber> <typeOfFirstFixedSurface> <paramId>
! Output:
!   FLEXPART_GRIB2_PARAM_DISPATCH_V1
!   <count>
!   <label> <discipline> <parameterCategory> <parameterNumber> <typeOfFirstFixedSurface> <paramId> <is6>
!
! Ported reference: FLEXPART 11.2 windfields_mod.f90:4302-4401.
! ---------------------------------------------------------------------------
program grib2_param_dispatch_oracle
  use windfields_mod, only: grib2_to_grib1_param
  implicit none

  character(len=512) :: input_path, output_path
  character(len=64) :: label
  integer :: count, row, discipline, category, number, surface, param_id, is6
  integer :: input_unit, output_unit

  call get_command_argument(1, input_path)
  call get_command_argument(2, output_path)
  if (len_trim(input_path) == 0 .or. len_trim(output_path) == 0) then
    error stop 'usage: grib2_param_dispatch_oracle <input> <output>'
  end if

  open(newunit=input_unit, file=trim(input_path), status='old', action='read')
  open(newunit=output_unit, file=trim(output_path), status='new', action='write')
  read(input_unit, *) count
  if (count < 1) error stop 'no dispatch tuples'
  write(output_unit, '(a)') 'FLEXPART_GRIB2_PARAM_DISPATCH_V1'
  write(output_unit, '(i0)') count
  do row = 1, count
    read(input_unit, *) label, discipline, category, number, surface, param_id
    call grib2_to_grib1_param(discipline, category, number, surface, param_id, is6)
    write(output_unit, '(a,6(1x,i0))') trim(label), discipline, category, number, &
      surface, param_id, is6
  end do
  close(input_unit)
  close(output_unit)
end program grib2_param_dispatch_oracle
