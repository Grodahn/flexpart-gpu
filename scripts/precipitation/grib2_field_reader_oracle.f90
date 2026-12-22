program grib2_field_reader_oracle
  ! Companion of grib2_cp_reader_oracle.f90 for #357 (GRIB2 compatibility matrix).
  !
  ! The #211 harness reports LSP and CP only. This driver runs the same
  ! unmodified gridcheck_ecmwf and readwind_ecmwf and reports every field that
  ! readwind_ecmwf stores from a prepared file, including snow depth sd
  ! [m water equivalent] and total cloud cover tcc [1]. A GRIB2 message that the
  ! reader does not recognise is skipped with a warning and leaves its array
  ! untouched. The arrays are therefore set to NOT_STORED between the two calls,
  ! so a lost field is visible instead of showing undefined memory.
  ! No upstream routine is copied or changed.
  !
  ! Reference: FLEXPART 11.2 windfields_mod.f90:1784-2463 (readwind_ecmwf).
  use com_mod, only: path, length, ideltas, nxshift, numbnests, nxmaxn, nymaxn
  use windfields_mod, only: gridcheck_ecmwf, readwind_ecmwf, wfname, nxmax, nymax, &
    nuvzmax, nwzmax, nx, ny, nxfield, nlev_ec, nuvz, nwz, lsprec, convprec, sd, tcc, &
    ps, msl, u10, v10, tt2, td2, sshf, ssr, sfcstress, oro, excessoro, lsm, tth, qvh
  implicit none
  integer, parameter :: memory_slot = 1, file_index = 1
  real, parameter :: NOT_STORED = -9999.
  integer :: output_unit
  character(len=1024) :: input_dir, input_name, output_path
  real(kind=4), allocatable :: uuh(:,:,:), vvh(:,:,:), wwh(:,:,:)

  call get_command_argument(1, input_dir)
  call get_command_argument(2, input_name)
  call get_command_argument(3, output_path)
  if (len_trim(input_dir) == 0 .or. len_trim(input_name) == 0 .or. len_trim(output_path) == 0) &
    error stop 'usage: grib2-field-reader-oracle <input-dir/> <file> <output>'

  ! Same forward, regional run state as grib2_cp_reader_oracle.f90.
  ideltas=1
  nxshift=0
  numbnests=0
  nxmaxn=0
  nymaxn=0
  path(3)=trim(input_dir)
  length(3)=len_trim(input_dir)
  allocate(wfname(1))
  wfname(file_index)=trim(input_name)

  call gridcheck_ecmwf
  allocate(uuh(0:nxmax-1,0:nymax-1,nuvzmax), vvh(0:nxmax-1,0:nymax-1,nuvzmax))
  allocate(wwh(0:nxmax-1,0:nymax-1,nwzmax))
  lsprec=NOT_STORED; convprec=NOT_STORED; sd=NOT_STORED; tcc=NOT_STORED
  ps=NOT_STORED; msl=NOT_STORED; u10=NOT_STORED; v10=NOT_STORED
  tt2=NOT_STORED; td2=NOT_STORED; sshf=NOT_STORED; ssr=NOT_STORED
  sfcstress=NOT_STORED; oro=NOT_STORED; excessoro=NOT_STORED; lsm=NOT_STORED
  tth=NOT_STORED; qvh=NOT_STORED; uuh=NOT_STORED; vvh=NOT_STORED; wwh=NOT_STORED
  call readwind_ecmwf(file_index, memory_slot, uuh, vvh, wwh)

  open(newunit=output_unit, file=trim(output_path), status='new', action='write')
  write(output_unit,'(A)') 'FLEXPART_GRIB2_FIELD_READER_ORACLE_V1'
  write(output_unit,'(A,1X,A)') 'FILE', trim(input_name)
  write(output_unit,'(A,6(1X,I0))') 'GRID', nx, ny, nxfield, nlev_ec, nuvz, nwz
  call write_field('LSP', lsprec(:,:,1,1,memory_slot))
  call write_field('CP', convprec(:,:,1,1,memory_slot))
  call write_field('SD', sd(:,:,1,memory_slot))
  call write_field('TCC', tcc(:,:,1,memory_slot))
  call write_field('PS', ps(:,:,1,memory_slot))
  call write_field('MSL', msl(:,:,1,memory_slot))
  call write_field('U10', u10(:,:,1,memory_slot))
  call write_field('V10', v10(:,:,1,memory_slot))
  call write_field('TT2', tt2(:,:,1,memory_slot))
  call write_field('TD2', td2(:,:,1,memory_slot))
  call write_field('SSHF', sshf(:,:,1,memory_slot))
  call write_field('SSR', ssr(:,:,1,memory_slot))
  call write_field('SFCSTRESS', sfcstress(:,:,1,memory_slot))
  call write_field('ORO', oro)
  call write_field('EXCESSORO', excessoro)
  call write_field('LSM', lsm)
  call write_levels('TTH', tth(:,:,1:nuvz,memory_slot))
  call write_levels('QVH', qvh(:,:,1:nuvz,memory_slot))
  call write_levels('UUH', uuh(:,:,1:nuvz))
  call write_levels('VVH', vvh(:,:,1:nuvz))
  call write_levels('WWH', wwh(:,:,1:nwz))
  close(output_unit)

contains

  ! One row per FLEXPART node (i, j), j=0 south; values in the reader's real4.
  subroutine write_field(name, values)
    character(len=*), intent(in) :: name
    real(kind=4), intent(in) :: values(0:,0:)
    integer :: i, j
    do j=0,ny-1
      do i=0,nxfield-1
        write(output_unit,'(A,1X,A,3(1X,I0),1X,ES16.9E2)') 'VALUE', name, 1, i, j, values(i,j)
      enddo
    enddo
  end subroutine write_field

  subroutine write_levels(name, values)
    character(len=*), intent(in) :: name
    real(kind=4), intent(in) :: values(0:,0:,:)
    integer :: i, j, k
    do k=1,size(values,3)
      do j=0,ny-1
        do i=0,nxfield-1
          write(output_unit,'(A,1X,A,3(1X,I0),1X,ES16.9E2)') 'VALUE', name, k, i, j, values(i,j,k)
        enddo
      enddo
    enddo
  end subroutine write_levels
end program grib2_field_reader_oracle
